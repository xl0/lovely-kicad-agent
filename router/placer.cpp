// Placer: puts the parts of a board that may move where they can be routed from. Simulated annealing on lines as a router would lay
// them: each net a tree, each line on the layer where it crosses least. Text in, text out, no libraries; it knows nothing of KiCad.
//
//   g++ -O3 -fopenmp -std=c++20 -o kicad-placer placer.cpp;  kicad-placer BOARD RESULT [key=value ...]
//
// Options and their defaults are in P. Each of `seeds` tries gets a thread; RESULT.1 is the best, RESULT.2 the next ...
// moves=0: nothing moves, the figures of what there is.
//
// Board, a line each, mm, y down, angles as KiCad counts them:
//   placement VERSION
//   layer I NAME TRACKS            in order; TRACKS 0: a plane
//   edge X Y X Y                   a piece of the outline, or of a cut-out
//   window X0 Y0 X1 Y1             only this piece of the board matters; what lies outside counts as at its border
//   area N X Y ...                 parts that move stay in there; more than one: in any of them
//   net ID PLANE WIDTH CLEARANCE VIA EDGE HOLE NAME   PLANE 1: joined by a via at each pad, no lines; 2: poured between
//                                the tracks, where these leave room; 3: laid already. EDGE, HOLE: how far its copper keeps from these
//   part I SIDE FREE X Y ANGLE NAME LIKE KIN   SIDE 0: front. LIKE: a number, the same for parts that are
//                                the same; KIN: for those that have the same footprint
//   turn PART X Y STEP             this one keeps the point X Y of its frame where it is, and may turn to any multiple of STEP degrees
//   yard PART SIDE N X Y ...       its courtyard, in the part's frame (unturned; on the back mirrored already)
//   pad PART NET LAYERS X Y W H ANGLE KIND PASTE   in the order that `term` counts; LAYERS a bit mask; W, H half its size;
//                                KIND 1: a hole without copper, 2: has its way to its plane. PASTE 1: solder paste goes on it
//   leave PART                     where it lies is no place for it: what it is on there counts. Else that is forgiven when places are mended, as somebody put it there
//   drill X Y R                    the hole of a via that stays: paste would run into it, also of the same net
//   copper NET LAYERS R X Y X Y    a track or via (then a point twice) that stays, R: half its width
//   keep PART KINDS LAYERS N X Y ...           p: no parts, t: no tracks, v: no vias. PART -1: in board coordinates
//   clear N X Y ...              no part that moves in there, on either side, also none that lies there now
//   dear COST SIDES M NET ... N X Y ...   ground that a part had better leave to tracks: COST for each mm2 it takes, SIDES 1: front, 2: back, 3: both.
//                                Parts on one of the M NETs may be there. Convex, in board coordinates
//   term WEIGHT PART PAD PART PAD GRAVE WITHIN   the first belongs near the second; from WITHIN mm on, from middle to middle, that is dear. 0: no such limit.
//                                 GRAVE: how much more than for others that counts where not all find room at their pins; for the search before that they are alike
//
// Parts that belong alike to chips of one footprint (LIKE of the part, KIN of the chip, the pads that join them) are placed as one:
// where one lies to its chip, all do. A chip with all of these round it is a unit. Of some tries the units are of two or three kinds,
// by the side where their lines leave. Only where a copy meets something is it placed on its own.
//
// Result: `part I X Y ANGLE NAME UNIT HEAD` for each that may move; HEAD: the part it belongs to, or -1; UNIT: the number of its place in a unit and the kind (3.0), `single` if it
// should have one but had no room there, or -; and `figure NAME VALUE`.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <random>
#include <set>
#include <sstream>
#include <string>
#include <vector>
#include <omp.h>

using namespace std;
const int VERSION = 7;
map<string, double> P = { { "moves", 500 }, /* for each part that may move */ { "seeds", 0 }, { "seed", 1 }, { "grid", 0.1 }, { "hot", 4 }, { "cold", 0.02 },
    { "room", 0.01 },    // mm more round each courtyard
    { "over", 20 },      // a mm of overlap, in mm of track
    { "cross", 3 },      // a crossing
    { "via", 3 },
    { "block", 1.5 },    // a line over a pad of another net
    { "access", 1.5 },   // a mm that a via has to stay off its pad
    { "walled", 6 },     // a pad with no place for a via
    { "full", 0.65 },    // how much of a layer's free room tracks can use
    { "tight", 3 },      // a mm of track with no room there
    { "fine", 300 },     // moves for each part with ways laid, after those with straight lines
    { "warm", 1 }, { "share", 0.5 }, /* two ways nearer than they may be, a cell */ { "wall", 1 }, /* a cell of a pad on the way */
    { "neat", 2 },     // for two neighbours in line
    { "keep", 0 },       // 1: begins with the places as they are, if they are on the board, and is not heated: it mends what lies there
    { "stay", 3 },       // then, for each part that does not stay where it is, and more the farther it goes
    { "row", 4 },        // and for each of up to two of its like that it stands in a row with
    { "alike", 1 },      // for a part that only turns, if all of them have one angle
    { "kinds", 0 },      // of units; 0: one in half of the tries, two and three in the others
    { "seconds", 0 },    // the time for a try; 0: no limit
    { "firm", 5 },       // so many times dearer both are at the end
    { "knot", 10 },      // for two parts that hang on one chip, each at a pin of its own, and lie so that their lines cross: out of the order of the pins
    { "steep", 10 },     // for each mm that a part is farther from its pin than it should be
    { "wire", 1 }, { "term", 1 }, { "threads", 0 }, { "test", 0 } };

struct V { double x, y; };
typedef vector<V> Poly;
struct Pad { int part, net; unsigned layers; int kind = 0; int paste = 0; double x, y, w, h, a; vector<array<float, 2>> spots, grains; float grain = 0; /* mm2 that each of the points stands for */ };
struct Part { int side; bool free; V at; double a; string name; vector<Poly> yards[2]; vector<int> pads, nets, terms; double r = 0; /* reach of it all */ vector<double> angles; int like = 0, kin = 0;
    bool real = true; /* not a track or a keep-out */ int head = -1, tribe = -1; /* the part it belongs to, and all those that belong so to one of its kind */
    bool leaves = false; /* it lies where no part may be */ double step = 0; V pivot = { 0, 0 }; /* only turns, about this point of its frame, by so much */ double turn = 0; /* 180: joined the other way round than its tribe */ };
struct Net { bool plane = false, pour = false, laid = false; double width = 0.2, clear = 0.2, via = 0.6, edge = 0.3, hole = 0.25; string name; vector<int> pads; int first = 0; };
struct Term { double w; int a, b; double grave = 1, within = 0; };
struct Keep { bool p, t, v; unsigned layers; Poly poly; };
struct Dear { double cost; int sides; set<int> nets; Poly p; double x0, y0, x1, y1; }; vector<Dear> dear; vector<Poly> clear;
vector<vector<int>> fans; vector<int> fanOf;   // the terms of small parts at pins of one chip, by chip; and of each term which fan it is in, or -1
vector<Pad> pads; vector<Part> parts; vector<Net> nets; vector<Term> terms; vector<Keep> keeps; vector<array<V, 2>> edges;
map<array<int, 2>, vector<array<double, 3>>> drills; const double DRILLS = 2, PASTE = 0.1;   // holes of vias, by squares of so many mm; and how far paste keeps from them
vector<Poly> areas; vector<double> window; int tribes = 0; vector<char> tracks; int NL = 0, NE = 0; vector<int> mobile; map<int, int> netIndex;

inline V turned( V p, double a ) { double t = a * M_PI / 180, c = cos( t ), s = sin( t ); return { p.x * c + p.y * s, -p.x * s + p.y * c }; }
inline double octi( double dx, double dy ) { dx = fabs( dx ); dy = fabs( dy ); return max( dx, dy ) + 0.4142 * min( dx, dy ); }
double segDist( V p, V a, V b )
{
    double dx = b.x - a.x, dy = b.y - a.y, l = dx * dx + dy * dy, t = l > 0 ? ( ( p.x - a.x ) * dx + ( p.y - a.y ) * dy ) / l : 0;
    t = clamp( t, 0.0, 1.0 );
    return hypot( p.x - a.x - t * dx, p.y - a.y - t * dy );
}
bool inside( const Poly& p, V q )
{
    bool in = false;
    for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ )
        if( ( p[i].y > q.y ) != ( p[j].y > q.y ) && q.x < ( p[j].x - p[i].x ) * ( q.y - p[i].y ) / ( p[j].y - p[i].y ) + p[i].x ) in = !in;
    return in;
}
Poly hull( Poly p )
{
    sort( p.begin(), p.end(), []( V a, V b ) { return a.x < b.x || ( a.x == b.x && a.y < b.y ); } );
    Poly out;
    for( int k = 0; k < 2; k++ )
    {
        size_t base = out.size();
        for( V q : p )
        {
            while( out.size() >= base + 2 && ( out.back().x - out[out.size() - 2].x ) * ( q.y - out[out.size() - 2].y )
                   - ( out.back().y - out[out.size() - 2].y ) * ( q.x - out[out.size() - 2].x ) <= 1e-9 ) out.pop_back();
            out.push_back( q );
        }
        out.pop_back(); reverse( p.begin(), p.end() );
    }
    return out;
}
vector<Poly> convex( Poly p )   // pieces of a polygon, by cutting ears
{
    double s = 0; for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ ) s += p[j].x * p[i].y - p[i].x * p[j].y;
    if( s < 0 ) reverse( p.begin(), p.end() );
    auto turn = []( V a, V b, V c ) { return ( b.x - a.x ) * ( c.y - a.y ) - ( b.y - a.y ) * ( c.x - a.x ); };
    bool all = true; for( size_t i = 0; i < p.size(); i++ ) all &= turn( p[i], p[( i + 1 ) % p.size()], p[( i + 2 ) % p.size()] ) > -1e-6;
    if( all ) return { p };
    vector<Poly> out;
    while( p.size() > 3 )
    {
        bool cut = false;
        for( size_t i = 0; i < p.size() && !cut; i++ )
        {
            V a = p[( i + p.size() - 1 ) % p.size()], b = p[i], c = p[( i + 1 ) % p.size()];
            if( turn( a, b, c ) < 1e-12 ) { if( turn( a, b, c ) > -1e-12 ) { p.erase( p.begin() + i ); cut = true; } continue; }
            bool in = false;
            for( size_t k = 0; k < p.size(); k++ )
                if( k != i && k != ( i + 1 ) % p.size() && k != ( i + p.size() - 1 ) % p.size() )
                    in |= turn( a, b, p[k] ) > 1e-9 && turn( b, c, p[k] ) > 1e-9 && turn( c, a, p[k] ) > 1e-9;
            if( !in ) { out.push_back( { a, b, c } ); p.erase( p.begin() + i ); cut = true; }
        }
        if( !cut ) return { hull( p ) };
    }
    out.push_back( p );
    return out;
}
double shared( const Poly& a, const Poly& b )   // mm2 that lie in both of two convex shapes
{
    auto area2 = []( const Poly& p ) { double s = 0; for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ ) s += p[j].x * p[i].y - p[i].x * p[j].y; return s; };
    Poly out = a; const double way = area2( b ) < 0 ? -1 : 1;
    for( size_t i = 0, j = b.size() - 1; i < b.size() && !out.empty(); j = i++ )
    {
        auto in = [&]( V q ) { return way * ( ( b[i].x - b[j].x ) * ( q.y - b[j].y ) - ( b[i].y - b[j].y ) * ( q.x - b[j].x ) ); }; Poly next;
        for( size_t k = 0, l = out.size() - 1; k < out.size(); l = k++ )
        {
            const double u = in( out[l] ), v = in( out[k] );
            if( ( u < 0 ) != ( v < 0 ) ) next.push_back( { out[l].x + ( out[k].x - out[l].x ) * u / ( u - v ), out[l].y + ( out[k].y - out[l].y ) * u / ( u - v ) } );
            if( v >= 0 ) next.push_back( out[k] );
        }
        out = next;
    }
    return out.empty() ? 0 : fabs( area2( out ) ) / 2;
}
double depth( const Poly& a, const Poly& b, double room )   // how far two convex shapes reach into each other
{
    double least = 1e30;
    for( const Poly* p : { &a, &b } )
        for( size_t i = 0, j = p->size() - 1; i < p->size(); j = i++ )
        {
            double nx = ( *p )[i].y - ( *p )[j].y, ny = ( *p )[j].x - ( *p )[i].x, l = hypot( nx, ny ); if( l < 1e-9 ) continue;
            nx /= l; ny /= l;
            double a0 = 1e30, a1 = -1e30, b0 = 1e30, b1 = -1e30;
            for( V q : a ) { double d = q.x * nx + q.y * ny; a0 = min( a0, d ); a1 = max( a1, d ); }
            for( V q : b ) { double d = q.x * nx + q.y * ny; b0 = min( b0, d ); b1 = max( b1, d ); }
            double d = min( a1 - b0, b1 - a0 ) + room;
            if( d <= 0 ) return 0;
            least = min( least, d );
        }
    return least;
}

// How far a point is outside of where parts may be, by side, on a raster: the board without its edge, the keep-outs for parts, the fixed parts
struct Field
{
    double step = 0.1, x0, y0; int nx, ny; vector<float> d;
    double at( V p ) const
    {
        double x = ( p.x - x0 ) / step, y = ( p.y - y0 ) / step;
        if( x < 0 || y < 0 || x >= nx - 1 || y >= ny - 1 ) return 5 + hypot( max( { 0.0, -x, x - nx } ), max( { 0.0, -y, y - ny } ) ) * step;
        int i = x, j = y; double u = x - i, v = y - j; const float* q = &d[i + (size_t) j * nx];
        return ( q[0] * ( 1 - u ) + q[1] * u ) * ( 1 - v ) + ( q[nx] * ( 1 - u ) + q[nx + 1] * u ) * v;
    }
};
Field board, noVia, home;   // the outline, > 0 outside; that and where vias are not allowed; that and where parts that move may not go
void distances( vector<float>& d, int nx, int ny )   // squared distances to the cells that are 0 (Felzenszwalb)
{
    vector<double> f( max( nx, ny ) ), z( max( nx, ny ) + 1 ); vector<int> v( max( nx, ny ) );
    auto line = [&]( int n, auto get, auto set )
    {
        for( int i = 0; i < n; i++ ) f[i] = get( i );
        int k = 0; v[0] = 0; z[0] = -1e30; z[1] = 1e30;
        for( int q = 1; q < n; q++ )
        {
            double s;
            while( ( s = ( ( f[q] + (double) q * q ) - ( f[v[k]] + (double) v[k] * v[k] ) ) / ( 2.0 * q - 2.0 * v[k] ) ) <= z[k] ) k--;
            k++; v[k] = q; z[k] = s; z[k + 1] = 1e30;
        }
        k = 0;
        for( int q = 0; q < n; q++ ) { while( z[k + 1] < q ) k++; set( q, ( q - v[k] ) * (double) ( q - v[k] ) + f[v[k]] ); }
    };
    for( int x = 0; x < nx; x++ ) line( ny, [&]( int y ) { return d[x + (size_t) y * nx]; }, [&]( int y, double r ) { d[x + (size_t) y * nx] = r; } );
    for( int y = 0; y < ny; y++ ) line( nx, [&]( int x ) { return d[x + (size_t) y * nx]; }, [&]( int x, double r ) { d[x + (size_t) y * nx] = r; } );
}
template <class F> void fill( Field& f, const Poly& p, F set )
{
    double top = 1e30, bottom = -1e30; for( V q : p ) { top = min( top, q.y ); bottom = max( bottom, q.y ); }
    for( int y = max( 0, (int) ceil( ( top - f.y0 ) / f.step ) ); y <= min( f.ny - 1, (int) floor( ( bottom - f.y0 ) / f.step ) ); y++ )
    {
        vector<double> cuts; double v = f.y0 + y * f.step;
        for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ )
            if( ( p[i].y > v ) != ( p[j].y > v ) ) cuts.push_back( ( p[j].x - p[i].x ) * ( v - p[i].y ) / ( p[j].y - p[i].y ) + p[i].x );
        sort( cuts.begin(), cuts.end() );
        for( size_t i = 0; i + 1 < cuts.size(); i += 2 )
            for( int x = max( 0, (int) ceil( ( cuts[i] - f.x0 ) / f.step ) ); x <= min( f.nx - 1, (int) floor( ( cuts[i + 1] - f.x0 ) / f.step ) ); x++ ) set( f.d[x + (size_t) y * f.nx] );
    }
}
void fields()
{
    double x0 = 1e30, y0 = 1e30, x1 = -1e30, y1 = -1e30;
    for( auto& e : edges ) for( V q : e ) { x0 = min( x0, q.x ); y0 = min( y0, q.y ); x1 = max( x1, q.x ); y1 = max( y1, q.y ); }
    if( edges.empty() ) { cerr << "the board has no outline\n"; exit( 1 ); }
    if( !window.empty() ) { x0 = max( x0, window[0] ); y0 = max( y0, window[1] ); x1 = min( x1, window[2] ); y1 = min( y1, window[3] ); }
    board.x0 = x0 - 1; board.y0 = y0 - 1; board.step = max( 0.1, sqrt( ( x1 - x0 + 2 ) * ( y1 - y0 + 2 ) / 4e6 ) );
    board.nx = ( x1 - x0 + 2 ) / board.step + 2; board.ny = ( y1 - y0 + 2 ) / board.step + 2;
    // Inside by the parity of the edges to the left, whatever order they come in
    vector<char> in( (size_t) board.nx * board.ny );
    for( int y = 0; y < board.ny; y++ )
    {
        double v = board.y0 + ( y + 0.01 ) * board.step; vector<double> cuts;
        for( auto& [a, b] : edges ) if( ( a.y > v ) != ( b.y > v ) ) cuts.push_back( ( b.x - a.x ) * ( v - a.y ) / ( b.y - a.y ) + a.x );
        sort( cuts.begin(), cuts.end() );
        for( size_t i = 0; i + 1 < cuts.size(); i += 2 )
            for( int x = max( 0, (int) ceil( ( cuts[i] - board.x0 ) / board.step ) ); x <= min( board.nx - 1, (int) floor( ( cuts[i + 1] - board.x0 ) / board.step ) ); x++ ) in[x + (size_t) y * board.nx] = 1;
    }
    noVia = board;
    auto make = [&]( Field& f, bool vias )
    {
        f.d.assign( (size_t) f.nx * f.ny, 0 );
        for( size_t i = 0; i < f.d.size(); i++ ) f.d[i] = !in[i];
        if( vias ) for( auto& k : keeps ) if( k.v ) fill( f, k.poly, []( float& c ) { c = 1; } );
        vector<float> out( f.d ), back( f.d );
        for( auto& c : out ) c = c > 0 ? 1e12 : 0;
        for( auto& c : back ) c = c > 0 ? 0 : 1e12;
        distances( out, f.nx, f.ny ); distances( back, f.nx, f.ny );
        for( size_t i = 0; i < f.d.size(); i++ ) f.d[i] = ( sqrt( min( out[i], 1e8f ) ) - sqrt( min( back[i], 1e8f ) ) ) * f.step;   // > 0 outside
    };
    home = board; make( board, false ); make( noVia, true );
    if( !areas.empty() )
    {
        Field f = home; f.d.assign( in.size(), 0 ); for( auto& a : areas ) fill( f, a, []( float& c ) { c = 1; } );
        for( size_t i = 0; i < in.size(); i++ ) in[i] &= f.d[i] > 0;
    }
    make( home, false );
}

void read( const char* path )
{
    ifstream in( path ); string line;
    if( !in ) { cerr << path << " can't be read\n"; exit( 1 ); }
    auto poly = []( istringstream& s ) { int n; s >> n; Poly p( n ); for( auto& q : p ) s >> q.x >> q.y; return p; };
    nets.push_back( {} );
    while( getline( in, line ) )
    {
        istringstream s( line ); string what; s >> what;
        if( what == "placement" ) { int v; s >> v; if( v != VERSION ) { cerr << "the board is version " << v << ", this placer reads " << VERSION << "\n"; exit( 1 ); } }
        else if( what == "layer" ) { int i, t; string n; s >> i >> n >> t; tracks.push_back( t ); NL++; }
        else if( what == "edge" ) { V a, b; s >> a.x >> a.y >> b.x >> b.y; edges.push_back( { a, b } ); }
        else if( what == "net" ) { int id, pl; Net n; s >> id >> pl >> n.width >> n.clear >> n.via >> n.edge >> n.hole >> n.name; n.plane = pl; n.pour = pl == 2; n.laid = pl == 3; netIndex[id] = nets.size(); nets.push_back( n ); }
        else if( what == "window" ) { window.resize( 4 ); for( double& v : window ) s >> v; }
        else if( what == "area" ) areas.push_back( poly( s ) );
        else if( what == "copper" )
        {
            int n; Pad d; V a, b; Part p; double half; s >> n >> d.layers >> half >> a.x >> a.y >> b.x >> b.y; p.side = 0; p.free = p.real = false; p.name = "copper"; p.at = { ( a.x + b.x ) / 2, ( a.y + b.y ) / 2 };
            p.a = 0; d.x = d.y = 0; d.w = hypot( a.x - b.x, a.y - b.y ) / 2 + half; d.h = half; d.a = -atan2( b.y - a.y, b.x - a.x ) * 180 / M_PI; d.net = n ? netIndex[n] : 0; d.kind = 4;
            d.part = parts.size(); p.pads.push_back( pads.size() ); pads.push_back( d ); parts.push_back( p );
        }
        else if( what == "part" ) { int i, f; Part p; s >> i >> p.side >> f >> p.at.x >> p.at.y >> p.a >> p.name >> p.like >> p.kin; p.free = f; parts.push_back( p ); }
        else if( what == "turn" ) { int i; s >> i; Part& p = parts[i]; s >> p.pivot.x >> p.pivot.y >> p.step; }
        else if( what == "yard" )
        {
            int i, side; s >> i >> side; Poly p = poly( s ); Part& q = parts[i];
            if( q.free ) q.yards[side].insert( q.yards[side].end(), { p } ); else for( auto& c : convex( p ) ) q.yards[side].push_back( c );
        }
        else if( what == "pad" ) { int i, n; Pad p; s >> i >> n >> p.layers >> p.x >> p.y >> p.w >> p.h >> p.a >> p.kind >> p.paste; p.part = i; p.net = n ? netIndex[n] : 0; parts[i].pads.push_back( pads.size() ); pads.push_back( p ); }
        else if( what == "drill" ) { array<double, 3> h; s >> h[0] >> h[1] >> h[2]; drills[{ (int) floor( h[0] / DRILLS ), (int) floor( h[1] / DRILLS ) }].push_back( h ); }
        else if( what == "leave" ) { int i; s >> i; parts[i].leaves = true; }
        else if( what == "clear" ) { Keep q; q.poly = poly( s ); q.layers = ~0u; q.p = true; q.t = q.v = false; keeps.push_back( q ); clear.push_back( q.poly ); }
        else if( what == "dear" )
        {
            Dear d; int m, n; s >> d.cost >> d.sides >> m; while( m-- ) { s >> n; d.nets.insert( netIndex[n] ); } d.p = poly( s );
            d.x0 = d.y0 = 1e9; d.x1 = d.y1 = -1e9; for( V q : d.p ) { d.x0 = min( d.x0, q.x ); d.x1 = max( d.x1, q.x ); d.y0 = min( d.y0, q.y ); d.y1 = max( d.y1, q.y ); } dear.push_back( d );
        }
        else if( what == "keep" )
        {
            int i; string k; Keep q; s >> i >> k >> q.layers; q.poly = poly( s );
            q.p = k.find( 'p' ) != string::npos; q.t = k.find( 't' ) != string::npos; q.v = k.find( 'v' ) != string::npos;
            if( i >= 0 ) { if( parts[i].free && !parts[i].step ) continue; if( parts[i].step ) q.p = false; for( V& v : q.poly ) { v = turned( v, parts[i].a ); v.x += parts[i].at.x; v.y += parts[i].at.y; } }
            keeps.push_back( q );
        }
        else if( what == "term" ) { Term t; int a, j, b, k; s >> t.w >> a >> j >> b >> k >> t.grave >> t.within;
            if( j >= (int) parts.at( a ).pads.size() || k >= (int) parts.at( b ).pads.size() ) { cerr << "term: " << parts[a].name << " or " << parts[b].name << " has no such pad\n"; exit( 1 ); }
            t.a = parts[a].pads[j]; t.b = parts[b].pads[k]; terms.push_back( t ); }
    }
    for( auto& k : keeps ) if( k.p )   // where no parts may be is like a part that stays
    {
        Part p; p.free = p.real = false; p.a = 0; p.at = { 0, 0 }; p.name = "a keep-out"; for( V q : k.poly ) { p.at.x += q.x / k.poly.size(); p.at.y += q.y / k.poly.size(); }
        for( auto c : convex( k.poly ) ) { for( V& q : c ) { q.x -= p.at.x; q.y -= p.at.y; } for( int side : { 0, 1 } ) if( k.layers >> ( side ? NL - 1 : 0 ) & 1 ) p.yards[side].push_back( c ); }
        p.side = !p.yards[1].empty(); parts.push_back( p );
    }
    for( size_t i = 0; i < pads.size(); i++ ) if( pads[i].net && pads[i].kind != 4 ) nets[pads[i].net].pads.push_back( i );
    for( auto& n : nets ) { n.first = NE; if( !n.plane && n.pads.size() > 1 ) NE += n.pads.size() - 1; }
    for( size_t i = 0; i < parts.size(); i++ )
    {
        Part& p = parts[i]; set<int> ns;
        for( auto& side : p.yards )
        {
            if( p.free && side.size() > 1 ) { Poly all; for( auto& y : side ) all.insert( all.end(), y.begin(), y.end() ); side = { hull( all ) }; }
            else if( p.free ) for( auto& y : side ) y = hull( y );
            for( auto& y : side ) for( V q : y ) p.r = max( p.r, hypot( q.x, q.y ) );
        }
        for( int k : p.pads )
        {
            Pad& d = pads[k]; p.r = max( p.r, hypot( d.x, d.y ) + hypot( d.w, d.h ) );
            if( d.net && !nets[d.net].plane && nets[d.net].pads.size() > 1 ) ns.insert( d.net );
            double g = nets[d.net].clear, u0 = d.w + g / 2, v0 = d.h + g / 2; int nu = ceil( u0 / 0.2 ), nv = ceil( v0 / 0.2 );
            for( int u = 0; u < nu; u++ ) for( int v = 0; v < nv; v++ )
            { V q = turned( { u0 * ( ( 2 * u + 1.0 ) / nu - 1 ), v0 * ( ( 2 * v + 1.0 ) / nv - 1 ) }, d.a ); d.grains.push_back( { float( d.x + q.x ), float( d.y + q.y ) } ); }
            d.grain = 4 * u0 * v0 / ( nu * nv );
            // Places for a via to this pad, the nearest first: beside its sides and corners, in the part's frame
            Net& n = nets[d.net]; double off = n.via / 2 + 0.05;
            if( d.net && d.kind != 2 && !n.laid ) for( double more : { 0.0, 0.35, 0.8 } ) for( int u = -1; u <= 1; u++ ) for( int v = -1; v <= 1; v++ ) if( u || v )
            {
                double k = u && v ? 0.75 : 1; V q = turned( { u * ( d.w + ( off + more ) * k ), v * ( d.h + ( off + more ) * k ) }, d.a );
                d.spots.push_back( { float( d.x + q.x ), float( d.y + q.y ) } );
            }
        }
        p.nets.assign( ns.begin(), ns.end() );
        if( p.free ) mobile.push_back( i );
    }
    for( size_t t = 0; t < terms.size(); t++ ) { int a = pads[terms[t].a].part, b = pads[terms[t].b].part; parts[a].terms.push_back( t ); if( b != a ) parts[b].terms.push_back( t ); }
    map<array<int, 4>, vector<int>> alike;
    for( int i : mobile )
    {
        // Two pads that mirror each other: it may as well be joined the other way round
        Part& p = parts[i]; const bool even = p.pads.size() == 2 && [&]( Pad& a, Pad& b ) { return hypot( a.x + b.x, a.y + b.y ) < 0.01 && fabs( a.w - b.w ) + fabs( a.h - b.h ) < 0.01; }( pads[p.pads[0]], pads[p.pads[1]] );
        double most = 0; array<int, 4> key;
        for( int t : p.terms ) if( pads[terms[t].a].part == i && pads[terms[t].b].part != i && terms[t].w > most )
        {
            most = terms[t].w; p.head = pads[terms[t].b].part; auto place = []( int part, int pad ) { return int( find( parts[part].pads.begin(), parts[part].pads.end(), pad ) - parts[part].pads.begin() ); };
            const int a = place( i, terms[t].a ); p.turn = even && a ? 180 : 0; key = { p.like, parts[p.head].kin, even ? 0 : a, place( p.head, terms[t].b ) };
        }
        if( p.head >= 0 ) alike[key].push_back( i );
    }
    // Two of a tribe at one chip have a place each
    for( auto& [key, all] : alike )
    {
        map<int, int> at; for( int i : all ) at[parts[i].head]++; int most = 0; for( auto [h, n] : at ) most = max( most, n );
        if( at.size() < 2 ) continue;
        map<int, int> next; for( int i : all ) parts[i].tribe = tribes + next[parts[i].head]++; tribes += most;
    }
    fanOf.assign( terms.size(), -1 ); map<int, int> fan;
    for( size_t t = 0; t < terms.size(); t++ )
    {
        const Pad &a = pads[terms[t].a], &b = pads[terms[t].b]; const Net& n = nets[a.net];
        if( terms[t].w < 0.5 || a.net != b.net || !a.net || n.plane || !( a.layers & b.layers ) || parts[a.part].pads.size() > 4 || parts[b.part].pads.size() < 6 ) continue;
        if( !fan.count( b.part ) ) { fan[b.part] = fans.size(); fans.push_back( {} ); }
        fanOf[t] = fan[b.part]; fans[fanOf[t]].push_back( t );
    }
    { vector<set<int>> heads( tribes ); for( int i : mobile ) if( parts[i].tribe >= 0 ) heads[parts[i].tribe].insert( parts[i].head ); for( int i : mobile ) if( parts[i].tribe >= 0 && heads[parts[i].tribe].size() < 2 ) parts[i].tribe = -1; }
    for( int i : mobile )   // upright, or as those lie that it belongs to
    {
        if( const double step = parts[i].step ) { for( double a = 0; a < 359.99; a += step ) parts[i].angles.push_back( a ); continue; }
        set<double> base = { 0 };
        if( const int h = parts[i].head; h >= 0 && parts[h].step ) for( double a = 0; a < 359.99; a += parts[h].step ) base.insert( fmod( a, 90 ) );
        for( int t : parts[i].terms ) for( int k : { terms[t].a, terms[t].b } ) if( !parts[pads[k].part].free ) base.insert( fmod( parts[pads[k].part].a + 720, 90 ) );
        for( double b : base ) for( int k = 0; k < 4; k++ ) parts[i].angles.push_back( b + 90 * k );
    }
}

typedef mt19937_64 Random;
struct State
{
    vector<V> at; vector<double> ang; vector<vector<Poly>> yard[2]; vector<vector<array<double, 4>>> box[2];   // by part, in board coordinates
    // Pads, and the lines of all nets, each net's in a place of its own; a line that is not there has no length and no net
    vector<float> px, py, pr, pw, ph, pc, ps;   // pr: reach; pw, ph: half size upright
    vector<float> ax, ay, bx, by; vector<int> enet, elayer; vector<double> eown; /* what it costs but for crossings */ vector<float> reach; /* what each pad costs for its via */
    double wire = 0, cross = 0, blocks = 0, vias = 0, over = 0, access = 0, term = 0;
    // Parts by cells of the board
    double cell = 4; int gx, gy; double gx0, gy0; vector<vector<int>> bin;

    void put( int i, V p, double a )
    {
        at[i] = p; ang[i] = a; double t = a * M_PI / 180, c = cos( t ), s = sin( t ); Part& q = parts[i];
        for( int side : { 0, 1 } ) for( size_t k = 0; k < q.yards[side].size(); k++ )
        {
            auto& b = box[side][i][k]; b = { 1e30, 1e30, -1e30, -1e30 };
            for( size_t m = 0; m < q.yards[side][k].size(); m++ )
            {
                V v = q.yards[side][k][m]; v = yard[side][i][k][m] = { p.x + v.x * c + v.y * s, p.y - v.x * s + v.y * c };
                b = { min( b[0], v.x ), min( b[1], v.y ), max( b[2], v.x ), max( b[3], v.y ) };
            }
        }
        for( int k : q.pads )
        {
            Pad& d = pads[k]; px[k] = p.x + d.x * c + d.y * s; py[k] = p.y - d.x * s + d.y * c;
            double u = ( a + d.a ) * M_PI / 180, cu = cos( u ), su = sin( u ); pc[k] = cu; ps[k] = su;
            pw[k] = fabs( d.w * cu ) + fabs( d.h * su ); ph[k] = fabs( d.w * su ) + fabs( d.h * cu );
        }
    }
    vector<vector<int>> homes;   // the cells that a part's circle touches
    void enter( int i )
    {
        double r = parts[i].r; homes[i].clear();
        for( int y = clamp( int( ( at[i].y - r - gy0 ) / cell ), 0, gy - 1 ); y <= clamp( int( ( at[i].y + r - gy0 ) / cell ), 0, gy - 1 ); y++ )
            for( int x = clamp( int( ( at[i].x - r - gx0 ) / cell ), 0, gx - 1 ); x <= clamp( int( ( at[i].x + r - gx0 ) / cell ), 0, gx - 1 ); x++ )
            { bin[x + y * gx].push_back( i ); homes[i].push_back( x + y * gx ); }
    }
    void leave( int i ) { for( int h : homes[i] ) { auto& b = bin[h]; *find( b.begin(), b.end(), i ) = b.back(); b.pop_back(); } }
    vector<int> seen; int stamp = 0;
    template <class F> void around( V p, double r, F f )
    {
        stamp++;
        for( int y = clamp( int( ( p.y - r - gy0 ) / cell ), 0, gy - 1 ); y <= clamp( int( ( p.y + r - gy0 ) / cell ), 0, gy - 1 ); y++ )
            for( int x = clamp( int( ( p.x - r - gx0 ) / cell ), 0, gx - 1 ); x <= clamp( int( ( p.x + r - gx0 ) / cell ), 0, gx - 1 ); x++ )
                for( int i : bin[x + y * gx] ) if( seen[i] != stamp ) { seen[i] = stamp; if( hypot( at[i].x - p.x, at[i].y - p.y ) < r + parts[i].r ) f( i ); }
    }

    State()
    {
        size_t n = parts.size(), m = pads.size(); at.resize( n ); ang.resize( n ); homes.resize( n ); seen.assign( n, 0 );
        for( auto v : { &px, &py, &pr, &pw, &ph, &pc, &ps, &reach } ) v->assign( m, 0 );
        for( auto v : { &ax, &ay, &bx, &by } ) v->assign( NE, 0 );
        enet.assign( NE, -1 ); elayer.assign( NE, 0 ); eown.assign( NE, 0 );
        for( int side : { 0, 1 } ) { yard[side].resize( n ); box[side].resize( n ); for( size_t i = 0; i < n; i++ ) { yard[side][i] = parts[i].yards[side]; box[side][i].resize( yard[side][i].size() ); } }
        for( size_t k = 0; k < m; k++ ) pr[k] = hypot( pads[k].w, pads[k].h );
        gx0 = board.x0; gy0 = board.y0; gx = board.nx * board.step / cell + 1; gy = board.ny * board.step / cell + 1; bin.resize( gx * gy ); cx = board.nx * board.step / CELL + 2; cy = board.ny * board.step / CELL + 2;
        for( size_t i = 0; i < n; i++ ) { put( i, parts[i].at, parts[i].a ); enter( i ); }
    }

    // ---- what it costs

    vector<V> corners( int k ) const
    {
        const Pad& d = pads[k]; double c = pc[k], z = ps[k]; vector<V> out;
        for( auto [u, v] : { array<int, 2>{ -1, -1 }, { 1, -1 }, { 1, 1 }, { -1, 1 } } ) out.push_back( { px[k] + u * d.w * c + v * d.h * z, py[k] - u * d.w * z + v * d.h * c } );
        return out;
    }
    double room = P["room"];
    // Of a part with all others (but for those in `light`), and with what is outside; and how much its pads lack to holes, edges and copper
    // When places are mended, what lies tight as somebody placed it is no fault
    bool mends = false;
    bool stays( int i ) const { return !parts[i].free || ( !parts[i].leaves && hypot( at[i].x - parts[i].at.x, at[i].y - parts[i].at.y ) < 1e-3 && fabs( remainder( ang[i] - parts[i].a, 360 ) ) < 0.01 ); }
    double overlap( int i, const vector<char>* light = nullptr, double most = 1e30 )   // most: if it is more, by how much doesn't matter
    {
        double sum = 0; const bool still = mends && stays( i );
        if( !still ) for( int side : { 0, 1 } ) for( auto& y : yard[side][i] )
        {
            double worst = 0;
            for( size_t k = 0, j = y.size() - 1; k < y.size(); j = k++ ) { worst = max( worst, home.at( y[k] ) ); worst = max( worst, home.at( { ( y[k].x + y[j].x ) / 2, ( y[k].y + y[j].y ) / 2 } ) ); }
            sum += worst;
        }
        if( !still ) for( int k : parts[i].pads ) if( pads[k].kind != 1 && board.at( { px[k], py[k] } ) > -pr[k] - 1.5 )   // near an edge
        {
            const auto c = corners( k ); double worst = 0; const double gap = nets[pads[k].net].edge + 0.01; for( V v : c ) worst = max( worst, board.at( v ) );
            for( auto& e : edges ) if( segDist( { px[k], py[k] }, e[0], e[1] ) < pr[k] + gap )
                for( size_t a = 0, b = c.size() - 1; a < c.size(); b = a++ ) worst = max( worst, gap - min( { segDist( c[a], e[0], e[1] ), segDist( e[0], c[a], c[b] ), segDist( e[1], c[a], c[b] ) } ) );
            sum += worst;
        }
        if( !still && !drills.empty() ) for( int k : parts[i].pads ) if( pads[k].paste )   // off the holes of vias
        {
            const double far = pr[k] + PASTE + 1;
            for( int y = floor( ( py[k] - far ) / DRILLS ); y <= floor( ( py[k] + far ) / DRILLS ); y++ ) for( int x = floor( ( px[k] - far ) / DRILLS ); x <= floor( ( px[k] + far ) / DRILLS ); x++ )
                if( auto it = drills.find( { x, y } ); it != drills.end() ) for( auto& h : it->second )
                {
                    const double dx = h[0] - px[k], dy = h[1] - py[k], u = fabs( dx * pc[k] - dy * ps[k] ) - pads[k].w, v = fabs( dx * ps[k] + dy * pc[k] ) - pads[k].h;
                    sum += max( 0.0, PASTE + h[2] - ( u < 0 && v < 0 ? max( u, v ) : hypot( max( u, 0.0 ), max( v, 0.0 ) ) ) );
                }
        }
        if( sum <= most ) around( at[i], parts[i].r + 1, [&]( int j ) {
            if( j == i || sum > most || ( light && ( *light )[j] ) || ( still && stays( j ) ) ) return;
            for( int side : { 0, 1 } ) for( size_t a = 0; a < yard[side][i].size(); a++ ) for( size_t b = 0; b < yard[side][j].size(); b++ )
            {
                auto &p = box[side][i][a], &q = box[side][j][b];
                if( p[0] < q[2] + room && q[0] < p[2] + room && p[1] < q[3] + room && q[1] < p[3] + room ) sum += depth( yard[side][i][a], yard[side][j][b], room );
            }
            for( int k : parts[i].pads ) for( int q : parts[j].pads )
            {
                const Pad &a = pads[k], &b = pads[q]; if( !( a.layers & b.layers ) || ( a.net == b.net && a.net ) ) continue;
                double gap = a.kind == 1 ? nets[b.net].hole : b.kind == 1 ? nets[a.net].hole : max( nets[a.net].clear, nets[b.net].clear );
                if( fabs( px[k] - px[q] ) < pw[k] + pw[q] + gap && fabs( py[k] - py[q] ) < ph[k] + ph[q] + gap ) sum += depth( corners( k ), corners( q ), gap + 0.01 );
            }
        } );
        return sum;
    }
    // The way from a pad to the nearest place for its via, by what is around it
    double way( int k )
    {
        const Pad& d = pads[k]; const Net& n = nets[d.net]; if( d.spots.empty() || d.layers == ( 1u << NL ) - 1 ) return 0;
        static thread_local vector<int> near; near.clear();
        double reach = pr[k] + n.via * 1.5 + 1.2; V p = { px[k], py[k] };
        around( p, reach, [&]( int j ) { for( int q : parts[j].pads ) if( fabs( px[q] - p.x ) < reach + pw[q] && fabs( py[q] - p.y ) < reach + ph[q] ) near.push_back( q ); } );
        double t = ang[d.part] * M_PI / 180, c = cos( t ), s = sin( t ); int count = 0; const V& o = at[d.part];
        for( auto& [sx, sy] : d.spots )
        {
            V v = { o.x + sx * c + sy * s, o.y - sx * s + sy * c }; int ring = count++ / 8;
            if( noVia.at( v ) > -( n.via / 2 + n.clear ) ) continue;
            bool ok = true;
            for( int q : near )
            {
                double dx = v.x - px[q], dy = v.y - py[q], gap = n.via / 2 + ( pads[q].net == d.net && d.net ? 0.0 : max( n.clear, nets[pads[q].net].clear ) );
                if( fabs( dx ) > pw[q] + gap || fabs( dy ) > ph[q] + gap ) continue;
                double u = fabs( dx * pc[q] - dy * ps[q] ) - pads[q].w, w = fabs( dx * ps[q] + dy * pc[q] ) - pads[q].h;
                if( hypot( max( u, 0.0 ), max( w, 0.0 ) ) < gap - 1e-4 ) { ok = false; break; }
            }
            if( ok ) return ring == 0 ? 0 : ring == 1 ? 0.35 : 0.8;
        }
        return -1;
    }
    double wayCost( int k )
    {
        static thread_local double A = P["access"], W = P["walled"];
        double w = way( k ); bool plane = nets[pads[k].net].plane; double c = w < 0 ? W : w * A;
        return plane ? c : c * 0.3;
    }

    void tree( int n, vector<array<int, 2>>& pairs )   // the shortest one over its pads
    {
        Net& t = nets[n]; int m = t.pads.size(); static thread_local vector<float> d; static thread_local vector<int> from; d.assign( m, 1e30f ); from.assign( m, 0 );
        int at = 0; d[0] = -1; pairs.clear();
        for( int e = 0; e < m - 1; e++ )
        {
            float best = 1e30f; int next = 0; int p = t.pads[at];
            for( int j = 0; j < m; j++ ) if( d[j] >= 0 )
            {
                int q = t.pads[j]; float w = octi( px[q] - px[p], py[q] - py[p] ) + ( pads[p].layers & pads[q].layers ? 0 : cV );
                if( pads[p].part == pads[q].part ) w *= 0.5;
                if( w < d[j] ) { d[j] = w; from[j] = at; }
                if( d[j] < best ) { best = d[j]; next = j; }
            }
            int a = t.pads[from[next]], b = t.pads[next]; pairs.push_back( { min( a, b ), max( a, b ) } );
            d[next] = -1; at = next;
        }
    }
    vector<array<int, 2>> ends = vector<array<int, 2>>( NE );
    // What crosses a line on each layer
    void crossings( int e, double* by_layer )
    {
        float x1 = ax[e], y1 = ay[e], x2 = bx[e], y2 = by[e], dx = x2 - x1, dy = y2 - y1; int self = enet[e] >= 0 ? enet[e] : who;
        static thread_local vector<uint8_t> hit; hit.resize( NE );
        const float *A = ax.data(), *B = ay.data(), *C = bx.data(), *D = by.data(); const int* N = enet.data(); uint8_t* H = hit.data();
        #pragma GCC ivdep
        for( int k = 0; k < NE; k++ )
        {
            float p = ( A[k] - x1 ) * dy - ( B[k] - y1 ) * dx, q = ( C[k] - x1 ) * dy - ( D[k] - y1 ) * dx;
            float ex = C[k] - A[k], ey = D[k] - B[k];
            float r = ( x1 - A[k] ) * ey - ( y1 - B[k] ) * ex, s = ( x2 - A[k] ) * ey - ( y2 - B[k] ) * ex;
            H[k] = ( ( p > 0 ) != ( q > 0 ) ) & ( ( r > 0 ) != ( s > 0 ) ) & ( N[k] >= 0 ) & ( N[k] != self );
        }
        for( int l = 0; l < NL; l++ ) by_layer[l] = 0;
        for( int k = 0; k < NE; k++ ) if( H[k] ) by_layer[elayer[k]] += 1;
    }
    int who = -1;
    bool over_pad( int e, int q ) const   // does a line come too near to a pad?
    {
        const Net& n = nets[own[e]]; double g = n.width / 2 + max( n.clear, nets[pads[q].net].clear ) - 0.02, w = pads[q].w + g, h = pads[q].h + g;
        auto framed = [&]( double x, double y ) { x -= px[q]; y -= py[q]; return V{ x * pc[q] - y * ps[q], x * ps[q] + y * pc[q] }; };
        auto [x1, y1] = framed( ax[e], ay[e] ); auto [x2, y2] = framed( bx[e], by[e] );
        if( min( x1, x2 ) > w || max( x1, x2 ) < -w || min( y1, y2 ) > h || max( y1, y2 ) < -h ) return false;
        double dx = x2 - x1, dy = y2 - y1, t0 = 0, t1 = 1;
        for( auto [p, d, r] : { array<double, 3>{ x1, dx, w }, array<double, 3>{ y1, dy, h } } )
        {
            if( fabs( d ) < 1e-9 ) continue;
            double a = ( -r - p ) / d, b = ( r - p ) / d; if( a > b ) swap( a, b );
            t0 = max( t0, a ); t1 = min( t1, b );
        }
        return t0 < t1;
    }
    vector<int> own;   // whose place a line has
    void blocked( int e, double* by_layer )   // pads of other nets that lie under it, on each layer
    {
        for( int l = 0; l < NL; l++ ) by_layer[l] = 0;
        float lx = min( ax[e], bx[e] ) - 0.3f, hx = max( ax[e], bx[e] ) + 0.3f, ly = min( ay[e], by[e] ) - 0.3f, hy = max( ay[e], by[e] ) + 0.3f; int n = own[e];
        const float *X = px.data(), *Y = py.data(), *W = pw.data(), *H = ph.data(); static thread_local vector<uint8_t> hit; int m = pads.size(); hit.resize( m ); uint8_t* T = hit.data();
        #pragma GCC ivdep
        for( int q = 0; q < m; q++ ) T[q] = ( X[q] + W[q] > lx ) & ( X[q] - W[q] < hx ) & ( Y[q] + H[q] > ly ) & ( Y[q] - H[q] < hy );
        for( int q = 0; q < m; q++ ) if( T[q] && ( pads[q].net != n ) && over_pad( e, q ) ) for( int l = 0; l < NL; l++ ) if( pads[q].layers >> l & 1 ) by_layer[l] += 1;
    }
    int changes( int e, int l ) const { auto [a, b] = ends[e]; return !( pads[a].layers >> l & 1 ) + !( pads[b].layers >> l & 1 ); }
    // Room for tracks: what lines and pads take of each cell of each layer, in mm2
    static constexpr double CELL = 1; int cx, cy; vector<float> lines, solid; double tight = 0;
    double cF = P["full"] * CELL * CELL, cG = P["tight"];
    double lack( float l, float q ) const { return min<double>( l, max( 0.0, l + q - cF ) ); }
    template <class F> void shares( double x, double y, F f ) const   // a point's share of the four cells around it
    {
        x = clamp( ( x - gx0 ) / CELL - 0.5, 0.0, cx - 1.001 ); y = clamp( ( y - gy0 ) / CELL - 0.5, 0.0, cy - 1.001 ); int i = x, j = y; float u = x - i, v = y - j; int c = i + j * cx;
        f( c, ( 1 - u ) * ( 1 - v ) ); f( c + 1, u * ( 1 - v ) ); f( c + cx, ( 1 - u ) * v ); f( c + cx + 1, u * v );
    }
    void take( vector<float>& of, int c, int layer, float mm2 )
    {
        size_t k = c + (size_t) layer * cx * cy; float before = lack( lines[k], solid[k] ); of[k] += mm2; tight += ( lack( lines[k], solid[k] ) - before ) / 0.35;
    }
    void takeLine( int e, int sign )
    {
        const Net& n = nets[own[e]]; double dx = bx[e] - ax[e], dy = by[e] - ay[e], l = hypot( dx, dy ), w = n.width + n.clear; int m = ceil( l / 0.3 );
        for( int k = 0; k < m; k++ ) { double t = ( k + 0.5 ) / m; shares( ax[e] + t * dx, ay[e] + t * dy, [&]( int c, float f ) { take( lines, c, elayer[e], sign * f * w * l / m ); } ); }
        // a via at each end that has to change layers takes its room everywhere
        for( int q : ends[e] ) if( !( pads[q].layers >> elayer[e] & 1 ) ) viaAt( q, sign );
    }
    void viaAt( int q, int sign ) { double d = nets[pads[q].net].via + nets[pads[q].net].clear; for( int l = 0; l < NL; l++ ) if( tracks[l] ) shares( px[q], py[q], [&]( int c, float f ) { take( solid, c, l, sign * f * 0.785 * d * d ); } ); }
    void takePads( int i, int sign )
    {
        double t = ang[i] * M_PI / 180, c0 = cos( t ), s0 = sin( t );
        for( int k : parts[i].pads )
        {
            const Pad& d = pads[k];
            for( auto& [x, y] : d.grains ) shares( at[i].x + x * c0 + y * s0, at[i].y - x * s0 + y * c0, [&]( int c, float f ) { for( int l = 0; l < NL; l++ ) if( tracks[l] && d.layers >> l & 1 ) take( solid, c, l, sign * f * d.grain ); } );
            if( nets[d.net].plane && !nets[d.net].laid && d.kind != 2 && d.layers != ( 1u << NL ) - 1 && NL > 1 ) viaAt( k, sign );
        }
    }
    double lackOn( int e, int layer )   // of a line that would be there
    {
        const Net& n = nets[own[e]]; double dx = bx[e] - ax[e], dy = by[e] - ay[e], l = hypot( dx, dy ), w = n.width + n.clear, sum = 0; int m = ceil( l / 0.3 );
        for( int k = 0; k < m; k++ ) { double t = ( k + 0.5 ) / m; shares( ax[e] + t * dx, ay[e] + t * dy, [&]( int c, float f ) { size_t q = c + (size_t) layer * cx * cy; if( lines[q] + solid[q] + w * CELL > cF ) sum += f * l / m; } ); }
        return sum;
    }
    double cC = P["cross"], cB = P["block"], cV = P["via"], cO = P["over"], cT = P["term"], cL = P["wire"];
    // What a move changes, to take it back without working it out again
    struct Line { int e; float ax, ay, bx, by; array<int, 2> ends; int net, layer; double own; };
    struct { vector<Line> lines; vector<pair<int, double>> reach, own; vector<int> who; vector<V> at; vector<double> ang; double sums[8]; } old;
    void note( int e ) { old.lines.push_back( { e, ax[e], ay[e], bx[e], by[e], ends[e], enet[e], elayer[e], eown[e] } ); }
    // Takes a line in, on the layer where it costs least, or out; keeps the sums
    void in( int e, int n, array<int, 2> pair )
    {
        double x[32], b[32]; ends[e] = pair; auto [p, q] = pair; ax[e] = px[p]; ay[e] = py[p]; bx[e] = px[q]; by[e] = py[q];
        who = n; crossings( e, x ); blocked( e, b ); double best = 1e30; int layer = 0;
        for( int l = 0; l < NL; l++ ) if( tracks[l] ) { double c = x[l] * cC + b[l] * cB + changes( e, l ) * cV + cG * lackOn( e, l ); if( c < best ) { best = c; layer = l; } }
        elayer[e] = layer; cross += x[layer]; blocks += b[layer]; vias += changes( e, layer ); wire += octi( bx[e] - ax[e], by[e] - ay[e] );
        eown[e] = b[layer]; enet[e] = n; takeLine( e, 1 );
    }
    void out( int e )
    {
        takeLine( e, -1 ); double x[32]; who = enet[e]; enet[e] = -1; crossings( e, x ); cross -= x[elayer[e]]; blocks -= eown[e]; vias -= changes( e, elayer[e] ); wire -= octi( bx[e] - ax[e], by[e] - ay[e] );
    }
    void padsUnder( int i, int sign )   // the lines of nets that stay, over the pads of a part that moves
    {
        for( int q : parts[i].pads )
        {
            float lx = px[q] - pw[q] - 0.5f, hx = px[q] + pw[q] + 0.5f, ly = py[q] - ph[q] - 0.5f, hy = py[q] + ph[q] + 0.5f;
            const float *A = ax.data(), *B = ay.data(), *C = bx.data(), *D = by.data(); static thread_local vector<uint8_t> hit; hit.resize( NE ); uint8_t* T = hit.data();
            #pragma GCC ivdep
            for( int e = 0; e < NE; e++ ) T[e] = ( max( A[e], C[e] ) > lx ) & ( min( A[e], C[e] ) < hx ) & ( max( B[e], D[e] ) > ly ) & ( min( B[e], D[e] ) < hy );
            for( int e = 0; e < NE; e++ ) if( T[e] && enet[e] >= 0 && enet[e] != pads[q].net && ( pads[q].layers >> elayer[e] & 1 ) && over_pad( e, q ) ) { old.own.push_back( { e, eown[e] } ); blocks += sign; eown[e] += sign; }
        }
    }
    double termCost( int t ) const
    {
        const Term& q = terms[t]; double dx = max( 0.0f, fabs( px[q.a] - px[q.b] ) - pw[q.a] - pw[q.b] ), dy = max( 0.0f, fabs( py[q.a] - py[q.b] ) - ph[q.a] - ph[q.b] );
        return q.w * hypot( dx, dy ) + ( parts[pads[q.a].part].tribe >= 0 ? 0 : cSteep * strain( t ) );   // in a unit the pull of all copies is enough: more would break it up
    }
    double cSteep = P["steep"];
    // What it costs that the lines of small parts to the pins of one chip cross: those of `ts`, marked in termSeen, with all others
    double cKnot = P["knot"];
    double knots( const vector<int>& ts ) const
    {
        int n = 0;
        for( int t : ts ) if( fanOf[t] >= 0 ) for( int u : fans[fanOf[t]] ) if( termSeen[u] != mark || u > t )
        {
            const int a = terms[t].a, b = terms[t].b, c = terms[u].a, d = terms[u].b; if( pads[a].net == pads[c].net || !( pads[a].layers & pads[c].layers ) ) continue;
            auto side = [&]( int p, int q, int r ) { return ( px[q] - px[p] ) * ( py[r] - py[p] ) - ( py[q] - py[p] ) * ( px[r] - px[p] ) > 0; };
            n += side( a, b, c ) != side( a, b, d ) && side( c, d, a ) != side( c, d, b );
        }
        return cKnot * n;
    }
    double knots( int i ) { mark++; for( int t : parts[i].terms ) termSeen[t] = mark; return knots( parts[i].terms ); }
    double knots() { vector<int> all( terms.size() ); for( size_t t = 0; t < all.size(); t++ ) all[t] = t; mark++; for( int t : all ) termSeen[t] = mark; return knots( all ); }
    double toll( int i ) const   // for the ground it takes that tracks need
    {
        double sum = 0; if( !parts[i].free || ( mends && stays( i ) ) ) return 0;
        for( auto& d : dear )
        {
            if( at[i].x + parts[i].r < d.x0 || at[i].x - parts[i].r > d.x1 || at[i].y + parts[i].r < d.y0 || at[i].y - parts[i].r > d.y1 ) continue;
            if( any_of( parts[i].nets.begin(), parts[i].nets.end(), [&]( int n ) { return d.nets.count( n ); } ) ) continue;
            for( int side : { 0, 1 } ) if( d.sides >> side & 1 ) for( auto& y : yard[side][i] ) sum += d.cost * shared( y, d.p );
        }
        return sum;
    }
    double strain( int t ) const { const Term& q = terms[t]; return q.within ? max( 0.0, hypot( px[q.a] - px[q.b], py[q.a] - py[q.b] ) - q.within ) : 0; }
    double cost() const { return cL * wire + cC * cross + cB * blocks + cV * vias + cO * hard * over + access + cT * term + cG * tight; }
    double hard = 1;
    vector<int> termSeen, padSeen; int mark = 0;

    // Moves parts and keeps all sums right
    void move( const vector<int>& who_, const vector<V>& to, const vector<double>& turn )
    {
        static thread_local vector<int> ns, ts, ks, gone; static thread_local vector<pair<int, vector<array<int, 2>>>> fresh; static thread_local vector<array<int, 2>> pairs;
        ns.clear(); ts.clear(); ks.clear(); gone.clear(); fresh.clear(); mark++;
        old.lines.clear(); old.reach.clear(); old.own.clear(); old.who = who_; old.at.clear(); old.ang.clear();
        double now[] = { wire, cross, blocks, vias, over, access, term, tight }; copy( now, now + 8, old.sums );
        for( int i : who_ )
        {
            old.at.push_back( at[i] ); old.ang.push_back( ang[i] );
            ns.insert( ns.end(), parts[i].nets.begin(), parts[i].nets.end() );
            for( int t : parts[i].terms ) if( termSeen[t] != mark ) { termSeen[t] = mark; ts.push_back( t ); }
            term -= toll( i );
        }
        sort( ns.begin(), ns.end() ); ns.erase( unique( ns.begin(), ns.end() ), ns.end() );
        auto touched = [&]() { for( int i : who_ ) around( at[i], parts[i].r + 2, [&]( int j ) { for( int k : parts[j].pads ) if( padSeen[k] != mark && !pads[k].spots.empty()
            && hypot( px[k] - at[i].x, py[k] - at[i].y ) < parts[i].r + pr[k] + 1.8 ) { padSeen[k] = mark; ks.push_back( k ); } } ); };
        touched();
        for( int t : ts ) term -= termCost( t );
        term -= knots( ts );
        // The parts first, without heed to lines, then of each net the lines that are others now
        for( size_t a = 0; a < who_.size(); a++ ) { over -= overlap( who_[a] ); leave( who_[a] ); }   // each without those before it
        for( int i : who_ ) movingNow[i] = mark;
        for( int n : ns ) for( int e = nets[n].first; e < nets[n].first + (int) nets[n].pads.size() - 1; e++ )
            if( movingNow[pads[ends[e][0]].part] == mark || movingNow[pads[ends[e][1]].part] == mark ) { note( e ); out( e ); }
        for( int i : who_ ) { padsUnder( i, -1 ); takePads( i, -1 ); }
        for( size_t a = 0; a < who_.size(); a++ ) { int i = who_[a]; put( i, to[a], turn[a] ); enter( i ); takePads( i, 1 ); over += overlap( i ); term += toll( i ); }
        for( int n : ns )
        {
            tree( n, pairs ); int first = nets[n].first, m = pairs.size(); static thread_local vector<char> has; has.assign( m, 0 );
            // Those that stay keep their place
            for( int e = first; e < first + m; e++ ) if( enet[e] == n )
            {
                int k = 0; while( k < m && ( has[k] || pairs[k] != ends[e] ) ) k++;
                if( k < m ) has[k] = 1; else { note( e ); out( e ); }
            }
            vector<array<int, 2>> rest; for( int k = 0; k < m; k++ ) if( !has[k] ) rest.push_back( pairs[k] );
            fresh.push_back( { n, rest } );
        }
        for( int i : who_ ) padsUnder( i, 1 );
        for( auto& [n, rest] : fresh ) { int e = nets[n].first; for( auto& p : rest ) { while( enet[e] >= 0 ) e++; in( e, n, p ); } }
        for( int t : ts ) term += termCost( t );
        term += knots( ts );
        touched();
        for( int k : ks ) { old.reach.push_back( { k, reach[k] } ); double w = wayCost( k ); access += w - reach[k]; reach[k] = w; }
    }
    void back()   // the last move
    {
        for( auto& l : old.lines ) if( enet[l.e] >= 0 && !( done[l.e] == mark ) ) { takeLine( l.e, -1 ); done[l.e] = mark; }
        for( int i : old.who ) { takePads( i, -1 ); leave( i ); }
        for( size_t a = 0; a < old.who.size(); a++ ) { put( old.who[a], old.at[a], old.ang[a] ); enter( old.who[a] ); takePads( old.who[a], 1 ); }
        for( size_t k = old.own.size(); k--; ) eown[old.own[k].first] = old.own[k].second;
        for( auto l = old.lines.rbegin(); l != old.lines.rend(); l++ )
        { int e = l->e; ax[e] = l->ax; ay[e] = l->ay; bx[e] = l->bx; by[e] = l->by; ends[e] = l->ends; enet[e] = l->net; elayer[e] = l->layer; eown[e] = l->own; }
        for( auto& l : old.lines ) if( l.net >= 0 && done[l.e] == mark ) { takeLine( l.e, 1 ); done[l.e] = 0; }
        for( auto [k, w] : old.reach ) reach[k] = w;
        double* q = old.sums; wire = q[0]; cross = q[1]; blocks = q[2]; vias = q[3]; over = q[4]; access = q[5]; term = q[6]; tight = q[7];
    }
    vector<int> movingNow, done;
    void start()
    {
        own.assign( NE, 0 ); for( size_t n = 1; n < nets.size(); n++ ) if( !nets[n].plane ) for( int e = nets[n].first; e < nets[n].first + (int) nets[n].pads.size() - 1; e++ ) own[e] = n;
        termSeen.assign( terms.size(), 0 ); padSeen.assign( pads.size(), 0 ); movingNow.assign( parts.size(), 0 ); done.assign( NE, 0 );
        sums();
    }
    double again()   // `tight` from nothing, for the test
    {
        auto l = lines, q = solid; double t = tight; lines.assign( lines.size(), 0 ); solid = lines; tight = 0;
        for( size_t i = 0; i < parts.size(); i++ ) takePads( i, 1 );
        for( int e = 0; e < NE; e++ ) if( enet[e] >= 0 ) takeLine( e, 1 );
        swap( t, tight ); lines = l; solid = q; return t;
    }
    void sums()   // all of them anew: also lets every line choose its layer again
    {
        wire = cross = blocks = vias = over = access = term = 0; lines.assign( (size_t) cx * cy * NL, 0 ); solid = lines; for( size_t i = 0; i < parts.size(); i++ ) takePads( i, 1 ); tight = 0; fill_n( enet.begin(), NE, -1 );
        vector<array<int, 2>> pairs;
        for( size_t n = 1; n < nets.size(); n++ ) if( !nets[n].plane && nets[n].pads.size() > 1 ) { tree( n, pairs ); int e = nets[n].first; for( auto& p : pairs ) in( e++, n, p ); }
        for( size_t t = 0; t < terms.size(); t++ ) term += termCost( t );
        term += knots(); for( int i : mobile ) term += toll( i );
        for( int i : mobile ) { leave( i ); }
        for( int i : mobile ) { enter( i ); over += overlap( i ); }
        for( size_t k = 0; k < pads.size(); k++ ) if( !pads[k].spots.empty() ) access += reach[k] = wayCost( k );
    }
};

double WIDTH = 0.2, CLEAR = 0.2, VIA = 0.6;   // of most nets
// The same with real ways: every net is laid on a raster around the pads that are there, over others where it has no other way, which
// costs. What a gap between two parts lets through, and whether a pin can be left at all, shows only here.
double STEP = 0.2; int NX, NY, NXY; vector<int> signalLayers; double PITCH = 0.3; // typical: a track and its distance
const double LEAVE = 6;     // mm
const double GREED = 1.3;   // how much the search trusts that the rest of the way is free: faster, not always the cheapest way
struct Laid
{
    State& s;
    struct Piece { int a, b; bool leaves = false; vector<int> cells, holes; int walls = 0; };   // from pad to pad. Cells: 2 * ( x + y * NX + signal layer * NXY ) + 1 if reached aslant
    // leaves: of a long line only the way out from pad a towards b; the rest counts as straight
    struct Way { vector<Piece> pieces; vector<int> centre, paint; double length = 0, walls = 0; int vias = 0, count = 0; };
    // Ways by thing: first the nets with lines, by number, then the pads that need a via to a plane
    vector<Way> ways; vector<int> stubs, stubOf; int things = 0; vector<int> thingSeen; int mark = 0;
    vector<uint16_t> centres, paints, wall, vwall; vector<uint32_t> whose, vwhose; vector<uint32_t> hash; vector<char> thingBox;
    vector<array<int, 4>> box;   // of a thing's way, in cells
    double length = 0, vias = 0, shared = 0, walls = 0, over = 0, term = 0, hard = 5; int ns = 0;
    double cS = P["share"], cW = P["wall"], cV = P["via"], cO = P["over"], cT = P["term"];
    vector<vector<array<int, 2>>> disk;   // cells round one, for each radius in use
    vector<int> dv, dt; // which of them holds the middles of others that are too near to a net's via or track
    vector<float> g; vector<int> stamp; vector<uint8_t> from; int run = 0;
    static int cellX( double x ) { return clamp( (int) lround( ( x - board.x0 ) / STEP ), 0, NX - 1 ); }
    static int cellY( double y ) { return clamp( (int) lround( ( y - board.y0 ) / STEP ), 0, NY - 1 ); }
    int cellAt( int k ) const { return cellX( s.px[k] ) + cellY( s.py[k] ) * NX; }

    Laid( State& state ) : s( state )
    {
        ns = signalLayers.size(); size_t n = (size_t) NXY * ns;
        centres.assign( n, 0 ); paints.assign( n, 0 ); wall.assign( n, 0 ); whose.assign( n, 0 ); vwall.assign( NXY, 0 ); vwhose.assign( NXY, 0 );
        rest.assign( n, 0 ); oldRun.assign( n, 0 ); g.assign( n, 0 ); stamp.assign( n, 0 ); from.assign( n, 0 );
        Random r( 1 ); for( size_t i = 0; i < nets.size() + 1; i++ ) hash.push_back( r() | 1 );
        auto round_ = [&]( double mm ) { vector<array<int, 2>> c; int d = min( 40.0, mm / STEP ); for( int y = -d; y <= d; y++ ) for( int x = -d; x <= d; x++ ) if( hypot( x, y ) * STEP < mm - 0.02 ) c.push_back( { x, y } ); disk.push_back( c ); return (int) disk.size() - 1; };
        for( auto& t : nets ) { double clear = max( t.clear, CLEAR ); dt.push_back( round_( WIDTH / 2 + t.width / 2 + clear ) ); dv.push_back( round_( WIDTH / 2 + t.via / 2 + clear ) ); }
        things = nets.size(); stubOf.assign( pads.size(), -1 );
        for( size_t k = 0; k < pads.size(); k++ ) if( pads[k].net && nets[pads[k].net].plane && !nets[pads[k].net].pour && !nets[pads[k].net].laid && pads[k].kind != 2 && pads[k].layers != ( 1u << NL ) - 1 ) { stubOf[k] = things++; stubs.push_back( k ); }
        ways.resize( things ); thingSeen.assign( things, 0 ); box.assign( things, { 0, 0, -1, -1 } );
        // What never moves
        for( int y = 0; y < NY; y++ ) for( int x = 0; x < NX; x++ )
        {
            V p = { board.x0 + x * STEP, board.y0 + y * STEP }; int c = x + y * NX;
            if( board.at( p ) > -0.3 ) { for( int l = 0; l < ns; l++ ) { wall[c + l * NXY]++; whose[c + l * NXY] += 7; } }
            if( noVia.at( p ) > -0.4 ) { vwall[c]++; vwhose[c] += 7; }
        }
        for( auto& k : keeps ) for( bool via : { false, true } ) if( via ? k.v : k.t )
        {
            double r = ( via ? VIA : WIDTH ) / 2 - STEP * 0.3, x0 = 1e30, y0 = 1e30, x1 = -1e30, y1 = -1e30; for( V q : k.poly ) { x0 = min( x0, q.x - r ); y0 = min( y0, q.y - r ); x1 = max( x1, q.x + r ); y1 = max( y1, q.y + r ); }
            for( int y = cellY( y0 ); y <= cellY( y1 ); y++ ) for( int x = cellX( x0 ); x <= cellX( x1 ); x++ )
            {
                V p = { board.x0 + x * STEP, board.y0 + y * STEP }; int c = x + y * NX; bool in = inside( k.poly, p );
                for( size_t i = 0, j = k.poly.size() - 1; i < k.poly.size() && !in; j = i++ ) in = segDist( p, k.poly[j], k.poly[i] ) < r;
                if( in && via ) { vwall[c]++; vwhose[c] += 7; }
                if( in && !via ) for( int l = 0; l < ns; l++ ) if( k.layers >> signalLayers[l] & 1 ) { wall[c + l * NXY]++; whose[c + l * NXY] += 7; }
            }
        }
        for( size_t i = 0; i < parts.size(); i++ ) walled( i, 1 );
        for( int i : mobile ) s.leave( i );
        for( int i : mobile ) { s.enter( i ); over += s.overlap( i ); term += s.toll( i ); neat += inLine( i ); }
        for( size_t t = 0; t < terms.size(); t++ ) term += s.termCost( t );
        term += s.knots();
        for( int t = 1; t < things; t++ ) lay( t );
        again();
    }
    void again()   // each once more, now that the others are there
    {
        for( int t = 1; t < things; t++ ) { take( t, -1 ); ways[t] = Way(); lay( t ); }
    }
    template <class F> void underPad( int k, double more, F f )   // cells whose middle is nearer than that
    {
        double w = s.pw[k] + more, h = s.ph[k] + more, pw = pads[k].w, ph = pads[k].h;
        for( int y = cellY( s.py[k] - h ); y <= cellY( s.py[k] + h ); y++ ) for( int x = cellX( s.px[k] - w ); x <= cellX( s.px[k] + w ); x++ )
        {
            double dx = board.x0 + x * STEP - s.px[k], dy = board.y0 + y * STEP - s.py[k];
            double u = max( 0.0, fabs( dx * s.pc[k] - dy * s.ps[k] ) - pw ), v = max( 0.0, fabs( dx * s.ps[k] + dy * s.pc[k] ) - ph );
            if( u * u + v * v < more * more ) f( x + y * NX );
        }
    }
    void walled( int i, int sign )
    {
        for( int k : parts[i].pads )
        {
            const Net& n = nets[pads[k].net]; double clear = max( n.clear, CLEAR ); uint32_t h = pads[k].net ? hash[pads[k].net] : 7;
            underPad( k, clear + WIDTH / 2 - STEP * 0.3, [&]( int c ) { for( int l = 0; l < ns; l++ ) if( pads[k].layers >> signalLayers[l] & 1 ) { wall[c + l * NXY] += sign; whose[c + l * NXY] += sign * h; } } );
            underPad( k, clear + VIA / 2 - STEP * 0.3, [&]( int c ) { vwall[c] += sign; vwhose[c] += sign * h; } );
            if( pads[k].layers != ( 1u << NL ) - 1 ) underPad( k, VIA / 2 - STEP * 0.3, [&]( int c ) { vwall[c] += sign; vwhose[c] += sign * 7; } );   // none in a pad, its own neither
        }
    }
    bool foreign( int c, int n ) const { return wall[c] && whose[c] != wall[c] * hash[n]; }
    bool viaForeign( int c, int n ) const { return vwall[c] && vwhose[c] != vwall[c] * hash[n]; }
    void take( int t, int sign )   // a way on the raster, or off it; keeps the sums
    {
        Way& w = ways[t]; double sum = 0;
        if( sign < 0 ) { for( int c : w.centre ) centres[c]--; for( int c : w.paint ) paints[c]--; length -= w.length; vias -= w.vias; walls -= w.walls; }
        for( int c : w.centre ) sum += paints[c];
        for( int c : w.paint ) sum += centres[c];
        if( sign > 0 ) { for( int c : w.centre ) centres[c]++; for( int c : w.paint ) paints[c]++; length += w.length; vias += w.vias; walls += w.walls; }
        shared += sign * sum;
    }
    // The cheapest way from cells to pad b, or with -1 to where a via can be; `out` has it from its end to its start. was: an older way that
    // begins at b: the new one may end where it meets that, and go on along it
    vector<int> oldRun; vector<float> rest;
    bool find( int n, const vector<int>& start, int b, Piece& out, const vector<int>* was = nullptr, bool leave = false )
    {
        static thread_local vector<pair<float, int>> heap; heap.clear(); run++;
        int bx = b < 0 ? 0 : cellX( s.px[b] ), by = b < 0 ? 0 : cellY( s.py[b] ); unsigned bl = b < 0 ? 0 : pads[b].layers; auto cmp = greater<pair<float, int>>();
        auto h = [&]( int c ) -> float { if( b < 0 ) return 0; int x = c % NXY % NX, y = c % NXY / NX; return octi( x - bx, y - by ) * STEP * GREED; };
        auto push = [&]( int c, float d, int dir ) { if( stamp[c] == run && g[c] <= d ) return; stamp[c] = run; g[c] = d; from[c] = dir; heap.push_back( { d + h( c ), c } ); push_heap( heap.begin(), heap.end(), cmp ); };
        int sx = start.empty() ? 0 : start[0] % NXY % NX, sy = start.empty() ? 0 : start[0] % NXY / NX;
        double all = 1e30; int meets = -1; size_t left = 0;
        if( was && b >= 0 )
        {
            float sum = 0;
            for( size_t i = 0; i < was->size(); i++ )
            {
                int c = ( *was )[i] / 2; if( foreign( c, n ) ) break;
                if( i ) sum += ( *was )[i - 1] / 2 / NXY != c / NXY ? cV : STEP * ( ( *was )[i - 1] & 1 ? 1.4142f : 1 ) + 2 * cS * paints[c];
                oldRun[c] = run; rest[c] = sum;
            }
        }
        for( int c : start ) push( c, 0, 20 );
        static const int DX[] = { 1, 1, 0, -1, -1, -1, 0, 1 }, DY[] = { 0, 1, 1, 1, 0, -1, -1, -1 };
        int end = -1, spent = 0;
        while( !heap.empty() )
        {
            auto [d, c] = heap.front(); pop_heap( heap.begin(), heap.end(), cmp ); heap.pop_back();
            if( d > g[c] + h( c ) + 1e-4 ) continue;
            int l = c / NXY, q = c % NXY, x = q % NX, y = q / NX; float now = g[c];
            if( d >= all ) break;
            if( was && oldRun[c] == run && now + rest[c] < all ) { all = now + rest[c]; meets = c; }
            if( leave && octi( x - sx, y - sy ) * STEP > LEAVE ) { end = c; break; }
            if( b >= 0 ? x == bx && y == by && ( bl >> signalLayers[l] & 1 ) : from[c] == 30 ) { end = c; meets = -1; break; }
            if( ++spent > 200000 || ( b < 0 && now > 4 ) ) break;
            if( from[c] < 8 || from[c] >= 20 || b >= 0 ) for( int k = 0; k < 8; k++ )
            {
                int u = x + DX[k], v = y + DY[k]; if( u < 0 || v < 0 || u >= NX || v >= NY ) continue;
                int e = c + DX[k] + DY[k] * NX; bool mine = owned[e] == ownRun;
                float step = STEP * ( k & 1 ? 1.4142f : 1 );
                push( e, now + ( mine ? step * 0.1f : step + 2 * cS * paints[e] + ( foreign( e, n ) ? cW : 0 ) ), k );
            }
            if( viaForeign( q, n ) ) continue;
            float cost = cV; for( int m = 0; m < ns; m++ ) cost += cS * 2 * paints[q + m * NXY];
            if( b < 0 ) { if( from[c] != 30 ) { int e = c; float d = now + cost; if( stamp[e] == run && from[e] != 30 ) { // a goal of its own: reached at that price
                        if( d < bestVia ) { bestVia = d; bestAt = e; } } } }
            else for( int m = 0; m < ns; m++ ) if( m != l ) push( q + m * NXY, now + cost, 10 + l );
            if( b < 0 && now > bestVia ) break;
        }
        if( b < 0 ) { end = bestAt; bestVia = 1e30; bestAt = -1; }
        if( meets >= 0 )
        {
            end = meets; for( left = 0; ( *was )[left] / 2 != meets; left++ ) out.cells.push_back( ( *was )[left] );
        }
        if( end < 0 ) return false;
        if( b < 0 ) out.holes.push_back( end % NXY );
        for( int c = end;; )
        {
            int f = from[c]; out.cells.push_back( 2 * c + ( f < 8 && f & 1 ) ); if( f >= 20 ) break;
            if( f >= 10 ) { c = c % NXY + ( f - 10 ) * NXY; }
            else c -= DX[f] + DY[f] * NX;
        }
        for( size_t i = 1; i < out.cells.size(); i++ ) if( out.cells[i] / 2 / NXY != out.cells[i - 1] / 2 / NXY ) out.holes.push_back( out.cells[i] / 2 % NXY );
        return true;
    }
    float bestVia = 1e30; int bestAt = -1;
    vector<int> owned = vector<int>( (size_t) NXY * signalLayers.size(), 0 ); int ownRun = 0;
    vector<int> movedNow = vector<int>( parts.size(), -1 );
    void lay( int t, Way* was = nullptr )   // was: the way before some parts moved: what these don't touch stays
    {
        Way w; static thread_local vector<int> holes, start; static thread_local vector<array<int, 2>> pairs, direct; vector<char> leaves; holes.clear(); ownRun++;
        int n = t < (int) nets.size() ? t : pads[stubs[t - nets.size()]].net;
        auto begin = [&]( int k ) { start.clear(); for( int l = 0; l < ns; l++ ) if( pads[k].layers >> signalLayers[l] & 1 ) start.push_back( cellAt( k ) + l * NXY ); };
        auto count = [&]( const Piece& p ) { int sum = 0; for( int c : p.cells ) sum += foreign( c / 2, n ); return sum; };
        pairs.clear();
        if( t >= (int) nets.size() ) pairs.push_back( { stubs[t - nets.size()], -1 } );
        else if( ( !nets[n].plane || nets[n].pour ) && !nets[n].laid && nets[n].pads.size() > 1 ) s.tree( n, direct );
        for( auto [a, b] : direct )
        {
            double far = octi( s.px[a] - s.px[b], s.py[a] - s.py[b] );
            if( far < 2.5 * LEAVE ) pairs.push_back( { a, b } ); else { pairs.push_back( { a, b } ); leaves.resize( pairs.size() ); leaves.back() = 1; pairs.push_back( { b, a } ); leaves.push_back( 1 ); w.length += far - 2 * LEAVE; }
        }
        leaves.resize( pairs.size() ); direct.clear(); w.pieces.reserve( pairs.size() );
        for( size_t i = 0; i < pairs.size(); i++ )   // what stays comes first: the others can join it
        {
            Piece p; p.a = pairs[i][0]; p.b = pairs[i][1]; bool stays = false, leave = leaves[i];
            if( was && movedNow[pads[p.a].part] != mark && ( p.b < 0 || leave || movedNow[pads[p.b].part] != mark ) )
                for( auto& q : was->pieces ) if( q.a == p.a && q.b == p.b && q.leaves == leave ) { if( count( q ) == q.walls ) { p = q; stays = true; } break; }
            if( stays ) { for( int c : p.cells ) owned[c / 2] = ownRun; pairs[i][0] = -1; w.pieces.push_back( std::move( p ) ); }
        }
        for( size_t i = 0; i < pairs.size(); i++ ) if( pairs[i][0] >= 0 )
        {
            auto [a, b] = pairs[i];
            // From the end that has moved, to join what is left of the old way
            Piece p; p.a = a; p.b = b; p.leaves = leaves[i]; const vector<int>* old = nullptr; int from = a, to = b; vector<int> turned;
            if( was && b >= 0 && !p.leaves ) for( auto& q : was->pieces ) if( q.a == a && q.b == b && !q.leaves && !q.cells.empty() )
            {
                bool ma = movedNow[pads[a].part] == mark, mb = movedNow[pads[b].part] == mark; if( ma && mb ) break;
                if( mb ) swap( from, to );   // `to` stays
                old = &q.cells; auto at = [&]( int c ) { return c / 2 % NXY == cellAt( to ); };
                if( !at( q.cells.front() ) ) { if( !at( q.cells.back() ) ) { old = nullptr; break; } turned.assign( q.cells.rbegin(), q.cells.rend() ); old = &turned; }
                break;
            }
            begin( from ); if( start.empty() || !find( n, start, to, p, old, p.leaves ) ) w.walls += 6 + ( b < 0 ? 0 : 2 * octi( s.px[a] - s.px[b], s.py[a] - s.py[b] ) );
            for( int c : p.cells ) owned[c / 2] = ownRun;
            p.walls = count( p ); w.pieces.push_back( std::move( p ) );
        }
        for( auto& p : w.pieces ) { w.centre.insert( w.centre.end(), p.cells.begin(), p.cells.end() ); holes.insert( holes.end(), p.holes.begin(), p.holes.end() ); }
        sort( w.centre.begin(), w.centre.end() );
        { size_t m = 0; for( size_t i = 0; i < w.centre.size(); i++ ) if( i + 1 == w.centre.size() || w.centre[i] / 2 != w.centre[i + 1] / 2 ) { int c = w.centre[i]; w.length += STEP * ( c & 1 ? 1.4142 : 1 ); w.centre[m++] = c / 2; } w.centre.resize( m ); }
        sort( holes.begin(), holes.end() ); holes.erase( unique( holes.begin(), holes.end() ), holes.end() );
        w.vias = holes.size(); box[t] = { NX, NY, -1, -1 };
        for( int c : w.centre )
        {
            int x = c % NXY % NX, y = c % NXY / NX; auto& b = box[t]; b = { min( b[0], x ), min( b[1], y ), max( b[2], x ), max( b[3], y ) };
            w.count += foreign( c, n );
            for( auto [u, v] : disk[dt[n]] ) if( x + u >= 0 && y + v >= 0 && x + u < NX && y + v < NY ) w.paint.push_back( c + u + v * NX );
        }
        for( int c : holes ) { int x = c % NX, y = c / NX; for( auto [u, v] : disk[dv[n]] ) if( x + u >= 0 && y + v >= 0 && x + u < NX && y + v < NY ) for( int l = 0; l < ns; l++ ) w.paint.push_back( c + u + v * NX + l * NXY ); }
        sort( w.paint.begin(), w.paint.end() ); w.paint.erase( unique( w.paint.begin(), w.paint.end() ), w.paint.end() );
        w.walls += w.count; if( nets[n].pour ) w.length *= 0.3;   // it is there anyway, if it finds a gap
        ways[t] = std::move( w ); take( t, 1 );
    }
    // How tidy it looks: neighbours in line
    double neat = 0, cN = P["neat"];
    int inLine( int i )
    {
        int sum = 0; double t = s.ang[i] * M_PI / 180, c = cos( t ), z = sin( t );
        s.around( s.at[i], parts[i].r + 1.5, [&]( int j ) {
            if( j == i || parts[j].side != parts[i].side || !parts[j].real ) return;
            double turn = fabs( remainder( s.ang[i] - s.ang[j], 90 ) ); if( turn > 0.01 ) return;
            double dx = s.at[j].x - s.at[i].x, dy = s.at[j].y - s.at[i].y; sum += fabs( dx * c - dy * z ) < 0.02 || fabs( dx * z + dy * c ) < 0.02;
        } );
        return sum;
    }
    // When places are mended: what leaves its own costs
    double away = 0; bool mends = false;
    double left( int i ) const { const double d = hypot( s.at[i].x - parts[i].at.x, s.at[i].y - parts[i].at.y ); return !mends || s.stays( i ) ? 0 : P["stay"] + 0.5 * d + P["row"] * rows[i]; }
    vector<int> rows;
    double cost() const { return away - cN * neat + length + cV * vias + cS * shared + cW * walls + cO * hard * over + cT * term; }

    struct { vector<pair<int, Way>> ways; vector<array<int, 4>> box; vector<int> who; vector<V> at; vector<double> ang; double over, term, neat, away; } old;
    void move( const vector<int>& who, const vector<V>& to, const vector<double>& turn )
    {
        static thread_local vector<int> ts, redo; ts.clear(); redo.clear(); mark++; s.mark++;
        old.ways.clear(); old.box.clear(); old.who = who; old.at.clear(); old.ang.clear(); old.over = over; old.term = term; old.neat = neat; old.away = away;
        auto want = [&]( int t ) { if( thingSeen[t] != mark ) { thingSeen[t] = mark; redo.push_back( t ); } };
        for( int i : who )
        {
            old.at.push_back( s.at[i] ); old.ang.push_back( s.ang[i] );
            for( int t : parts[i].terms ) if( s.termSeen[t] != s.mark ) { s.termSeen[t] = s.mark; ts.push_back( t ); }
            for( int n : parts[i].nets ) want( n );
            for( int k : parts[i].pads ) if( nets[pads[k].net].pour ) want( pads[k].net );
            for( int k : parts[i].pads ) if( stubOf[k] >= 0 ) want( stubOf[k] );
        }
        for( int t : ts ) term -= s.termCost( t );
        term -= s.knots( ts );
        for( int i : who ) { over -= s.overlap( i ); term -= s.toll( i ); neat -= inLine( i ); away -= left( i ); s.leave( i ); walled( i, -1 ); }
        for( size_t a = 0; a < who.size(); a++ ) { int i = who[a]; s.put( i, to[a], turn[a] ); s.enter( i ); away += left( i ); over += s.overlap( i ); term += s.toll( i ); neat += inLine( i ); walled( i, 1 ); }
        for( int t : ts ) term += s.termCost( t );
        term += s.knots( ts );
        // Whose way does it lie on now?
        for( int i : who )
        {
            double r = parts[i].r + 0.5; int x0 = cellX( s.at[i].x - r ), x1 = cellX( s.at[i].x + r ), y0 = cellY( s.at[i].y - r ), y1 = cellY( s.at[i].y + r );
            for( int t = 1; t < things; t++ ) if( thingSeen[t] != mark && box[t][0] <= x1 && box[t][2] >= x0 && box[t][1] <= y1 && box[t][3] >= y0 )
            {
                int n = t < (int) nets.size() ? t : pads[stubs[t - nets.size()]].net, count = 0;
                for( int c : ways[t].centre ) count += foreign( c, n );
                if( count != ways[t].count ) want( t );
            }
        }
        for( int t : redo ) { take( t, -1 ); old.ways.push_back( { t, std::move( ways[t] ) } ); old.box.push_back( box[t] ); ways[t] = Way(); }
        for( int i : who ) movedNow[i] = mark;
        for( size_t k = 0; k < redo.size(); k++ ) lay( redo[k], &old.ways[k].second );
    }
    void back()
    {
        for( auto& [t, w] : old.ways ) take( t, -1 );
        for( int i : old.who ) { s.leave( i ); walled( i, -1 ); }
        for( size_t a = 0; a < old.who.size(); a++ ) { int i = old.who[a]; s.put( i, old.at[a], old.ang[a] ); s.enter( i ); walled( i, 1 ); }
        for( size_t k = 0; k < old.ways.size(); k++ ) { auto& [t, w] = old.ways[k]; ways[t] = std::move( w ); box[t] = old.box[k]; take( t, 1 ); }
        over = old.over; term = old.term; neat = old.neat; away = old.away;
    }
};


struct Result { double cost = 1e30; vector<V> at; vector<double> ang; vector<string> unit; string figures; int kinds = 1; };

// The places in units: a slot is what all parts of a tribe (at chips of one kind) have in common, their place in the frame of the chip
struct Units
{
    vector<int> of; vector<vector<int>> members, followers; /* by slot, by chip */ vector<V> at; vector<double> ang; vector<char> alone; vector<int> kind; int kinds = 1;
    Units() : alone( parts.size() ), kind( parts.size(), 0 ) { sort( 1 ); }
    void sort( int k )   // into slots, by tribe and kind of chip
    {
        kinds = k; of.assign( parts.size(), -1 ); members.assign( tribes * k, {} ); followers.assign( parts.size(), {} ); vector<V> was = at; vector<double> turned = ang; at.assign( tribes * k, { 0, 0 } ); ang.assign( tribes * k, 0 );
        for( int i : mobile ) if( parts[i].tribe >= 0 && !alone[i] ) { of[i] = parts[i].tribe * k + kind[parts[i].head]; members[of[i]].push_back( i ); followers[parts[i].head].push_back( i ); }
        for( size_t q = 0; q < at.size() && !was.empty(); q++ ) { at[q] = was[q / k]; ang[q] = turned[q / k]; }
    }
    void release( int i ) { alone[i] = 1; erase( members[of[i]], i ); erase( followers[parts[i].head], i ); of[i] = -1; }
};

const double ALONE = 12;   // a copy that finds no room in its unit, in mm of track
double now() { static auto t = chrono::steady_clock::now(); return chrono::duration<double>( chrono::steady_clock::now() - t ).count(); }
V turnedTo( int i, double a )   // where the origin of a part that only turns lies then
{
    const Part& p = parts[i]; const V at = turned( p.pivot, p.a ), q = turned( p.pivot, a ); return { p.at.x + at.x - q.x, p.at.y + at.y - q.y };
}
double upright( double a ) { a = fmod( a, 360 ); return a < 0 ? a + 360 : a; }

Result anneal( int seed )
{
    Random rnd( seed * 7919 + 17 ); auto U = [&]( double a = 0, double b = 1 ) { return uniform_real_distribution<double>( a, b )( rnd ); };
    auto G = [&]( double s ) { return normal_distribution<double>( 0, s )( rnd ); };
    State s; s.start(); Units units; const double grid = P["grid"], cO = P["over"], began = now(), limit = P["seconds"], test = P["test"]; auto snap = [&]( double v ) { return round( v / grid ) * grid; };
    vector<int> who; vector<V> to; vector<double> turn;   // a move
    bool mends = false;

    // On the grid; that of its chip if it has a place in a unit or lies aslant with it
    auto snapped = [&]( int i, V p ) -> V
    {
        const int h = parts[i].head; if( h < 0 || parts[h].free || parts[i].tribe < 0 ) return { snap( p.x ), snap( p.y ) };
        V q = turned( { p.x - s.at[h].x, p.y - s.at[h].y }, -s.ang[h] ); q = turned( { snap( q.x ), snap( q.y ) }, s.ang[h] ); return { s.at[h].x + q.x, s.at[h].y + q.y };
    };
    // Where slot q's place puts all of its parts
    auto spread = [&]( int q, V p, double a )
    {
        for( int i : units.members[q] ) { const int h = parts[i].head; V v = turned( p, s.ang[h] ); who.push_back( i ); to.push_back( { s.at[h].x + v.x, s.at[h].y + v.y } ); turn.push_back( upright( a + parts[i].turn + s.ang[h] ) ); }
    };
    // Those that lie in units go with their chips
    auto carry = [&]()
    {
        for( size_t k = 0; k < who.size(); k++ ) for( int j : units.followers[who[k]] ) if( find( who.begin(), who.end(), j ) == who.end() )
        { V v = turned( units.at[units.of[j]], turn[k] ); who.push_back( j ); to.push_back( { to[k].x + v.x, to[k].y + v.y } ); turn.push_back( upright( units.ang[units.of[j]] + parts[j].turn + turn[k] ) ); }
    };
    auto pose = [&]( int i, V p, double a ) -> pair<V, double>   // a place as the chip sees it
    {
        const int h = parts[i].head; V q = turned( { p.x - s.at[h].x, p.y - s.at[h].y }, -s.ang[h] ); return { { snap( q.x ), snap( q.y ) }, upright( 90 * round( ( a - parts[i].turn - s.ang[h] ) / 90 ) ) };
    };
    // Few angles are better: of those that only turn, how many of a kind have which
    map<int, map<long, int>> has; map<int, int> turners;
    auto recount = [&]() { has.clear(); turners.clear(); for( int i : mobile ) if( parts[i].step ) { has[parts[i].kin][lround( upright( s.ang[i] ) * 100 )]++; turners[parts[i].kin]++; } };
    auto likeness = [&]( int i, double a ) { auto& h = has[parts[i].kin]; const long now = lround( upright( s.ang[i] ) * 100 ), then = lround( upright( a ) * 100 ); return now == then ? 0.0 : P["alike"] * 2 * ( h[then] + 1 - h[now] ) / turners[parts[i].kin]; };
    // What can be moved: a part, or a slot (from -1 down) with all that have it
    vector<int> movers; auto list = [&]() { movers.clear(); for( int i : mobile ) if( units.of[i] < 0 ) movers.push_back( i ); for( size_t q = 0; q < units.members.size(); q++ ) if( !units.members[q].empty() ) movers.push_back( -1 - (int) q ); };

    auto walk = [&]( auto& s2, double each, double hot, double cold, double wide, double share, bool tidy, auto tick )
    {
        list(); recount(); const double moves = each * movers.size(), t0 = now(), most = limit * share;
        double f = 0;
        for( long k = 0; k < (long) moves && f < 1; k++ )
        {
            if( limit && k % 16 == 0 ) f = max( f, ( now() - t0 ) / most );
            f = max( f, k / moves ); const double T = hot * pow( cold / hot, min( f, 1.0 ) ), sigma = max( 0.12, wide * pow( 1 - min( f, 1.0 ), 3 ) ); tick( k, f );
            const int m = movers[rnd() % movers.size()], q = -1 - m; const bool slot = m < 0; const int i = slot ? units.members[q][rnd() % units.members[q].size()] : m;   // of a slot, one stands for all
            double kind = U(); V p = s.at[i]; double a = s.ang[i]; auto& angles = parts[i].angles; int other = -1; who.clear(); to.clear(); turn.clear();
            double gain = 0;
            if( parts[i].step )   // only turns: anyhow, or as another of its kind
            {
                a = angles[rnd() % angles.size()]; if( kind < 0.4 ) { const int j = mobile[rnd() % mobile.size()]; if( parts[j].step && parts[j].kin == parts[i].kin ) a = s.ang[j]; }
                if( fabs( remainder( a - s.ang[i], 360 ) ) < 0.01 ) continue;
                p = turnedTo( i, a ); gain = likeness( i, a );
            }
            else if( mends && !slot && kind < 0.1 ) { p = parts[i].at; a = parts[i].a; }
            else if( tidy && kind < 0.12 )   // in line with a neighbour
            {
                vector<int> by; s.around( p, parts[i].r + 1.5, [&]( int j ) { if( j != i && parts[j].side == parts[i].side && parts[j].real ) by.push_back( j ); } ); if( by.empty() ) continue;
                const int j = by[rnd() % by.size()]; V v = turned( { p.x - s.at[j].x, p.y - s.at[j].y }, -s.ang[j] ); ( U() < 0.5 ? v.x : v.y ) = 0; v = turned( v, s.ang[j] ); p = { s.at[j].x + v.x, s.at[j].y + v.y };
                if( find( angles.begin(), angles.end(), s.ang[j] ) != angles.end() && U() < 0.5 ) a = s.ang[j];
            }
            else if( kind < 0.5 ) { const double d = U() < 0.5 ? sigma : 0.3; p = snapped( i, { p.x + G( d ), p.y + G( d ) } ); }
            else if( kind < 0.65 ) a = angles[rnd() % angles.size()];
            else if( kind < 0.8 )   // beside something it is joined to
            {
                int b = -1; if( !parts[i].terms.empty() && U() < 0.7 ) { auto& t = terms[parts[i].terms[rnd() % parts[i].terms.size()]]; b = pads[t.a].part == i ? t.b : t.a; }
                else if( !parts[i].nets.empty() ) { auto& n = nets[parts[i].nets[rnd() % parts[i].nets.size()]]; b = n.pads[rnd() % n.pads.size()]; }
                if( b < 0 )   // nothing draws it: anywhere
                {
                    p = { home.x0 + U() * home.nx * home.step, home.y0 + U() * home.ny * home.step }; if( home.at( p ) > 0 ) continue;
                    p = snapped( i, p );
                }
                else if( pads[b].part == i ) continue;
                else { const double d = parts[i].r + s.pr[b]; p = snapped( i, { s.px[b] + G( d ), s.py[b] + G( d ) } ); }
                a = angles[rnd() % angles.size()];
            }
            else if( kind < 0.92 )   // change places
            {
                if( slot ) { auto& f = units.followers[parts[i].head]; other = f[rnd() % f.size()]; if( units.of[other] == q ) continue; }
                else
                {
                    const int j = mobile[rnd() % mobile.size()]; if( j == i || units.of[j] >= 0 || parts[j].step || parts[j].side != parts[i].side || parts[j].r > 2 * parts[i].r || parts[i].r > 2 * parts[j].r ) continue;
                    if( U() < 0.7 && hypot( p.x - s.at[j].x, p.y - s.at[j].y ) > 4 * sigma + 3 ) continue;
                    auto fit = [&]( int i, double a ) { auto& all = parts[i].angles; return find( all.begin(), all.end(), a ) == all.end() || U() < 0.2 ? all[rnd() % all.size()] : a; };
                    who = { i, j }; to = { s.at[j], s.at[i] }; turn = { fit( i, s.ang[j] ), fit( j, s.ang[i] ) };
                }
            }
            else   // with all that belongs to it
            {
                if( slot ) continue;
                who = { i }; for( int t : parts[i].terms ) { const int j = pads[terms[t].a].part; if( j != i && parts[j].free && !parts[j].step && units.of[j] < 0 && find( who.begin(), who.end(), j ) == who.end() ) who.push_back( j ); }
                if( who.size() < 2 && units.followers[i].empty() ) continue;
                const V c = p, d = { snap( G( sigma ) ), snap( G( sigma ) ) }; const double by = U() < 0.4 ? 90 * ( 1 + rnd() % 3 ) : 0;
                for( int j : who ) { V v = turned( { s.at[j].x - c.x, s.at[j].y - c.y }, by ); to.push_back( { c.x + v.x + d.x, c.y + v.y + d.y } ); turn.push_back( upright( s.ang[j] + by ) ); }
            }
            pair<V, double> old, fresh, theirs; int q2 = -1;
            if( slot )
            {
                old = { units.at[q], units.ang[q] }; fresh = other < 0 ? pose( i, p, a ) : old;
                if( other >= 0 ) { q2 = units.of[other]; theirs = { units.at[q2], units.ang[q2] }; fresh = theirs; spread( q2, old.first, old.second ); units.at[q2] = old.first; units.ang[q2] = old.second; }
                spread( q, fresh.first, fresh.second ); units.at[q] = fresh.first; units.ang[q] = fresh.second;
            }
            else if( who.empty() ) { who = { i }; to = { p }; turn = { a }; }
            carry();
            const double was = s.ang[i], before = s2.cost(); s2.move( who, to, turn ); const double after = s2.cost() - gain;
            if( !( after > before && U() > exp( ( before - after ) / T ) ) ) { if( parts[i].step ) { auto& h = has[parts[i].kin]; h[lround( upright( was ) * 100 )]--; h[lround( upright( a ) * 100 )]++; } }
            else
            {
                s2.back();
                if( slot ) { units.at[q] = old.first; units.ang[q] = old.second; } if( q2 >= 0 ) { units.at[q2] = theirs.first; units.ang[q2] = theirs.second; }
            }
        }
    };
    // What lies on something goes to the nearest free place that costs least, a chip with its unit; out of its unit goes only what finds none in it
    auto lies = [&]( int i, double most = 1e30 ) { double o = s.overlap( i, nullptr, most ); for( int j : units.followers[i] ) if( o <= most ) o += s.overlap( j, nullptr, most ); return o; };
    vector<char> held( parts.size() );   // got their place at the pin by `claim`, and keep it
    auto settle = [&]( auto& s2 )
    {
        s2.hard = 5;
        // The places in units first: where few copies meet what can't step aside, and near
        vector<char> light( parts.size() ); for( int i : mobile ) light[i] = units.of[i] < 0 && units.followers[i].empty() && !parts[i].step;
        for( int pass = 0; pass < 2; pass++ ) for( size_t q = 0; q < units.members.size(); q++ ) if( auto& all = units.members[q]; !all.empty() )
        {
            const V from = units.at[q]; const double a0 = units.ang[q]; vector<V> was; vector<double> before; for( int i : all ) { was.push_back( s.at[i] ); before.push_back( s.ang[i] ); }
            auto lift = [&]() { for( int i : all ) s.leave( i ); };
            auto meet = [&]( int every ) { int n = 0; for( size_t k = 0; k < all.size(); k += every ) n += s.overlap( all[k], &light ) > 1e-3; return n; };
            if( !meet( 1 ) ) continue;
            struct Place { double cost; int alone; V at; double ang; }; vector<Place> found;
            auto look = [&]( V p, double a, int every )   // of many copies the coarse search asks some only
            {
                who.clear(); to.clear(); turn.clear(); spread( q, p, a ); lift(); for( size_t k = 0; k < who.size(); k++ ) { s.put( who[k], to[k], turn[k] ); s.enter( who[k] ); }
                double near = 0; for( int i : all ) for( int t : parts[i].terms ) near += s.termCost( t );
                const int n = meet( every ) * every; found.push_back( { near + ALONE * n, n, p, a } );
            };
            const auto cheaper = []( const Place& a, const Place& b ) { return a.cost < b.cost; };
            const double wide = parts[parts[all[0]].head].r + parts[all[0]].r + 0.5; const int every = 1 + all.size() / 24;
            if( wide < 12 ) for( int k = 0; k < 4; k++ ) for( double y = -wide; y <= wide; y += 0.3 ) for( double x = -wide; x <= wide; x += 0.3 ) look( { snap( x ), snap( y ) }, 90 * k, every );
            std::sort( found.begin(), found.end(), cheaper ); if( found.size() > 3 ) found.resize( 3 );
            found.push_back( { 0, 0, from, a0 } ); const vector<Place> round = found; found.clear();
            for( auto& c : round ) for( int y = -5; y <= 5; y++ ) for( int x = -5; x <= 5; x++ ) look( { c.at.x + x * grid, c.at.y + y * grid }, c.ang, 1 );
            lift(); for( size_t k = 0; k < all.size(); k++ ) { s.put( all[k], was[k], before[k] ); s.enter( all[k] ); }
            std::sort( found.begin(), found.end(), cheaper );
            const Place* best = &found[0]; double low = 1e30;
            for( size_t k = 0; k < min<size_t>( found.size(), 10 ); k++ )
            {
                units.at[q] = found[k].at; units.ang[q] = found[k].ang; who.clear(); to.clear(); turn.clear(); spread( q, found[k].at, found[k].ang ); carry(); s2.move( who, to, turn );
                if( const double c = s2.cost() - s2.over * cO * s2.hard + ALONE * found[k].alone; c < low ) { low = c; best = &found[k]; }
                s2.back();
            }
            units.at[q] = best->at; units.ang[q] = best->ang; who.clear(); to.clear(); turn.clear(); spread( q, best->at, best->ang ); carry(); s2.move( who, to, turn );
        }
        vector<char> hopeless = held, pushed( parts.size() ); const double t0 = now(); long moves = 0; vector<long> looked( parts.size(), -1 );   // when it last found no better place
        vector<int> large = mobile; std::stable_sort( large.begin(), large.end(), []( int a, int b ) { return parts[a].r > parts[b].r; } );   // these find room least
        for( int round = 0; round < 8; round++ ) for( int i : large ) if( !hopeless[i] && !( limit && now() - t0 > 0.25 * limit + 20 ) )
        {
            if( units.of[i] >= 0 ) { if( round < 2 || s.overlap( i, round < 6 ? &light : nullptr ) < 1e-3 ) continue; units.release( i ); moves++; }
            if( looked[i] == moves ) continue;
            if( ( round < 2 ? lies( i ) : s.overlap( i ) ) < 1e-3 ) continue;
            if( round >= 2 && lies( i ) < 1e-3 ) continue;
            const V from = s.at[i]; V bestTo = from; const double turn0 = s.ang[i]; double bestTurn = turn0, low = 1e30, least = lies( i ), asideTurn = 0; int since = 0, tried = 0; V aside = { 1e30, 0 };
            vector<char> smaller( parts.size() ); for( int j : mobile ) smaller[j] = parts[j].r < 0.8 * parts[i].r && units.of[j] < 0 && units.followers[j].empty() && !parts[j].step;
            const bool some = !units.followers[i].empty() || find( smaller.begin(), smaller.end(), 1 ) != smaller.end();
            auto put = [&]( bool back ) { static thread_local vector<V> at; static thread_local vector<double> ang; if( !back ) { at.clear(); ang.clear(); for( int j : who ) { at.push_back( s.at[j] ); ang.push_back( s.ang[j] ); } }
                for( int j : who ) s.leave( j );
                for( size_t k = 0; k < who.size(); k++ ) { s.put( who[k], back ? at[k] : to[k], back ? ang[k] : turn[k] ); s.enter( who[k] ); } };
            double r = 0;
            for( int ring = 0; r < 20 && since < 4 && tried < 40; ring++, r += r < 3 ? 0.2 : 0.5 )   // farther off in larger steps
            {
                if( parts[i].step && ring ) break;
                const int points = r < 3 ? max( 1, ring * 6 ) : 2 * M_PI * r / 0.5;
                for( int k = 0; k < points; k++ ) for( double a : parts[i].angles )
                {
                    const double t = 2 * M_PI * k / points; V p = parts[i].step ? turnedTo( i, a ) : snapped( i, { from.x + r * cos( t ), from.y + r * sin( t ) } );
                    who = { i }; to = { p }; turn = { a }; carry(); put( false ); const double o = lies( i, low < 1e30 ? 1e-3 : least ); const bool fits = o > 1e-3 && some && aside.x > 1e9 && s.overlap( i, &smaller, 1e-3 ) < 1e-3; put( true );
                    if( fits ) { aside = p; asideTurn = a; }
                    if( o > 1e-3 && ( low < 1e30 || o >= least ) ) continue;
                    if( o > 1e-3 ) { least = o; bestTo = p; bestTurn = a; continue; }   // better than nothing
                    if( ++tried > 40 ) continue;
                    s2.move( who, to, turn ); if( s2.cost() < low ) { low = s2.cost(); bestTo = p; bestTurn = a; }
                    s2.back();
                }
                since += low < 1e30;
            }
            const bool push = low == 1e30 && !pushed[i] && round < 5 && aside.x < 1e9;   // none near: where only smaller ones are, and these have to go. Once each
            if( push ) { pushed[i] = 1; bestTo = aside; bestTurn = asideTurn; low = 0; }
            hopeless[i] = low == 1e30 && round >= 2;
            if( bestTo.x != from.x || bestTo.y != from.y || bestTurn != turn0 ) moves++; else looked[i] = moves;
            who = { i }; to = { bestTo }; turn = { bestTurn }; carry(); s2.move( who, to, turn );
            if( push ) s.around( s.at[i], parts[i].r, [&]( int j ) { hopeless[j] = held[j]; } );
        }
    };

    // What still lies on something, or (`hold`) is too far from its pin: each goes to the best of some places near, again and again. What finds no better one
    // takes, now and then, the least bad other one: whoever is there is in its way then, and goes too. Lines count little here; the best state of all is kept.
    // What is in units goes with its chip
    auto away = [&]( int i ) { double d = 0; for( int t : parts[i].terms ) if( pads[terms[t].a].part == i ) d += s.strain( t ); return d; };
    auto shove = [&]( auto& s2, bool hold )
    {
        auto wrong = [&]( int i ) { return lies( i ) + ( hold ? max( 0.0, away( i ) - 0.2 ) + ( s.mends && s.stays( i ) ? 0 : s.knots( i ) / 10 ) : 0 ); };
        const double t0 = now(), NEAR = 0.01, YIELD = 0.4; const int PLACES = 80;
        const vector<V> was = s.at; const vector<double> old = s.ang; vector<V> bestAt = was; vector<double> bestAng = old; pair<size_t, double> least = { SIZE_MAX, 0 };
        vector<int> loose; for( int i : mobile ) if( units.of[i] < 0 && !held[i] ) loose.push_back( i );
        const int SWEEPS = min( 400, 40 + 40 * (int) loose.size() );   // few parts have tried all there is long before
        auto grave = [&]( int i ) { double g = 1; if( hold ) for( int t : parts[i].terms ) if( pads[terms[t].a].part == i ) g = max( g, terms[t].grave ); return (size_t) g; };
        auto put = [&]( int i, V p, double a ) { who = { i }; to = { p }; turn = { a }; carry(); for( size_t k = 0; k < who.size(); k++ ) { s.leave( who[k] ); s.put( who[k], to[k], turn[k] ); s.enter( who[k] ); } };
        auto bad = [&]( int i ) { double c = s.toll( i ) + 0.3 * hypot( s.at[i].x - was[i].x, s.at[i].y - was[i].y ); for( int t : parts[i].terms ) c += s.termCost( t ); return wrong( i ) + NEAR * c; };
        for( int sweep = 0; sweep < SWEEPS; sweep++ )
        {
            vector<int> stuck; double sum = 0; size_t worst = 0; for( int i : loose ) if( const double o = wrong( i ); o > 1e-3 ) { stuck.push_back( i ); sum += o; worst += grave( i ); }
            if( pair<size_t, double> n = { worst, sum }; n < least ) { least = n; bestAt = s.at; bestAng = s.ang; }
            if( stuck.empty() || ( limit && now() - t0 > 0.25 * limit ) ) break;
            shuffle( stuck.begin(), stuck.end(), rnd ); const double wide = 2 + 6.0 * sweep / SWEEPS;
            for( int i : stuck ) if( wrong( i ) > 1e-3 )   // it may have been freed meanwhile
            {
                struct Place { double bad; V at; double ang; }; const Place here = { bad( i ), s.at[i], s.ang[i] }; Place best = here, other = { 1e30, here.at, here.ang };
                for( int k = 0; k < PLACES; k++ )
                {
                    V c = here.at; double r = wide; const double kind = U();
                    if( kind < 0.3 && !parts[i].terms.empty() ) { auto& t = terms[parts[i].terms[rnd() % parts[i].terms.size()]]; const int b = pads[t.a].part == i ? t.b : t.a; c = { s.px[b], s.py[b] }; r = parts[i].r + s.pr[b] + 1; }
                    else if( kind < 0.45 ) r = 0.4;
                    else if( kind < 0.6 ) c = was[i];
                    const double d = r * sqrt( U() ), t = 2 * M_PI * U(), a = U() < 0.3 ? here.ang : parts[i].angles[rnd() % parts[i].angles.size()]; const V p = parts[i].step ? turnedTo( i, a ) : snapped( i, { c.x + d * cos( t ), c.y + d * sin( t ) } );
                    if( p.x == here.at.x && p.y == here.at.y && a == here.ang ) continue;
                    put( i, p, a ); const Place q = { bad( i ), p, a }; if( q.bad < other.bad ) other = q;
                }
                if( other.bad < here.bad - 1e-9 || U() < YIELD ) best = other;
                put( i, best.at, best.ang );
            }
        }
        who.clear(); to.clear(); turn.clear();
        for( int i : mobile )
        {
            s.leave( i ); s.put( i, was[i], old[i] ); s.enter( i );
            if( bestAt[i].x != was[i].x || bestAt[i].y != was[i].y || bestAng[i] != old[i] ) { who.push_back( i ); to.push_back( bestAt[i] ); turn.push_back( bestAng[i] ); }
        }
        if( !who.empty() ) s2.move( who, to, turn );
    };
    // What is too far from its pin after that: the best free place round the pin
    auto tighten = [&]( auto& s2 )
    {
        const double t0 = now(), most = 0.15 * limit + 5;
        for( int pass = 0; pass < 3; pass++ )
        {
            vector<pair<double, int>> far; for( size_t t = 0; t < terms.size(); t++ ) if( const int i = pads[terms[t].a].part; s.strain( t ) > 0.2 && parts[i].free && !parts[i].step && units.of[i] < 0 && units.followers[i].empty() ) far.push_back( { -s.strain( t ), (int) t } );
            std::sort( far.begin(), far.end() ); bool any = false;
            for( auto [less, t] : far )
            {
                if( now() - t0 > most ) return;
                const Term& q = terms[t]; const int i = pads[q.a].part; if( s.strain( t ) < 0.2 ) continue;
                const V pin = { s.px[q.b], s.py[q.b] }; auto worth = [&]() { double c = s2.cost(); for( int j : mobile ) if( parts[j].tribe >= 0 && units.of[j] < 0 ) for( int u : parts[j].terms ) if( pads[terms[u].a].part == j ) c += s.cSteep * s.strain( u ); return c; };
                const double before = worth(), reach = q.within + parts[i].r;
                struct Place { double far; V at; double ang; }; vector<Place> free;
                for( double y = -reach; y <= reach; y += 0.3 ) for( double x = -reach; x <= reach; x += 0.3 ) for( double a : parts[i].angles )
                {
                    const V p = snapped( i, { pin.x + x, pin.y + y } ), o = turned( { pads[q.a].x, pads[q.a].y }, a ); const double d = hypot( p.x + o.x - pin.x, p.y + o.y - pin.y ); if( d > q.within ) continue;
                    const V at = s.at[i]; const double ang = s.ang[i]; s.leave( i ); s.put( i, p, a ); s.enter( i );
                    if( s.overlap( i ) < 1e-3 ) free.push_back( { d, p, a } );
                    s.leave( i ); s.put( i, at, ang ); s.enter( i );
                }
                std::sort( free.begin(), free.end(), []( const Place& a, const Place& b ) { return a.far < b.far; } );
                double low = before - 0.1; const Place* best = nullptr;
                for( size_t k = 0; k < free.size(); k += 1 + free.size() / 60 )
                { who = { i }; to = { free[k].at }; turn = { free[k].ang }; s2.move( who, to, turn ); if( const double c = worth(); c < low ) { low = c; best = &free[k]; } s2.back(); }
                if( best ) { who = { i }; to = { best->at }; turn = { best->ang }; s2.move( who, to, turn ); any = true; }
            }
            if( !any ) break;
        }
    };
    // A graver one that is too far takes the best place at its pin where only less grave ones are, which have to go; `settle` finds them others
    auto grave = [&]( int i ) { double g = 1; for( int t : parts[i].terms ) if( pads[terms[t].a].part == i ) g = max( g, terms[t].grave ); return g; };
    auto ache = [&]( int i ) { double d = 0; for( int t : parts[i].terms ) if( pads[terms[t].a].part == i ) d += terms[t].grave * s.strain( t ); return d; };
    auto claim = [&]( auto& s2 )
    {
        vector<int> want; for( int i : mobile ) if( grave( i ) > 1 && ache( i ) > 0.5 && !parts[i].step && units.of[i] < 0 && units.followers[i].empty() ) want.push_back( i );
        std::stable_sort( want.begin(), want.end(), [&]( int a, int b ) { return pair{ grave( a ), parts[a].r } > pair{ grave( b ), parts[b].r }; } );
        bool any = false;
        for( int i : want )
        {
            vector<char> yields( parts.size() ); for( int j : mobile ) yields[j] = grave( j ) < grave( i ) && !held[j] && units.of[j] < 0 && units.followers[j].empty() && !parts[j].step;
            struct { double bad; V at; double ang; } best{ ache( i ) - 0.5, s.at[i], s.ang[i] }; bool found = false;
            for( int t : parts[i].terms ) if( const Term& q = terms[t]; pads[q.a].part == i && q.within && s.strain( t ) > 0.2 )
            {
                const V pin = { s.px[q.b], s.py[q.b] }; const double reach = q.within + parts[i].r;
                for( double y = -reach; y <= reach; y += 0.1 ) for( double x = -reach; x <= reach; x += 0.1 ) for( double a : parts[i].angles )
                {
                    const V p = snapped( i, { pin.x + x, pin.y + y } ), at = s.at[i]; const double ang = s.ang[i];
                    if( const V o = turned( { pads[q.a].x, pads[q.a].y }, a ); hypot( p.x + o.x - pin.x, p.y + o.y - pin.y ) > max( q.within, s.strain( t ) + q.within - 0.1 ) ) continue;
                    s.leave( i ); s.put( i, p, a ); s.enter( i );
                    if( const double bad = ache( i ) + 0.05 * hypot( s.px[q.a] - pin.x, s.py[q.a] - pin.y ); bad < best.bad && s.overlap( i, &yields, 1e-3 ) < 1e-3 ) { best = { bad, p, a }; found = true; }
                    s.leave( i ); s.put( i, at, ang ); s.enter( i );
                }
            }
            if( found ) { who = { i }; to = { best.at }; turn = { best.ang }; s2.move( who, to, turn ); held[i] = 1; any = true; }
        }
        return any;
    };
    // For a place at its pin others have to go; but if more lie on something in the end than before, it was too much to ask
    auto finish = [&]( auto& s2 )
    {
        auto lying = [&]() { int n = 0; for( int i : mobile ) n += s.overlap( i ) > 1e-3; return n; };
        settle( s2 ); tighten( s2 );
        auto back = [&]( const vector<V>& at, const vector<double>& ang ) { who.clear(); to.clear(); turn.clear(); for( int i : mobile ) if( s.at[i].x != at[i].x || s.at[i].y != at[i].y || s.ang[i] != ang[i] ) { who.push_back( i ); to.push_back( at[i] ); turn.push_back( ang[i] ); } s2.move( who, to, turn ); };
        const vector<V> was = s.at; const vector<double> old = s.ang; const Units kept = units; const int before = lying();
        shove( s2, true ); if( lying() ) settle( s2 ); if( lying() ) shove( s2, false );
        if( lying() > before )
        {
            units = kept; back( was, old ); shove( s2, false );
        }
        tighten( s2 );
        // The last resort, and only if all in all it is better then
        // Where there is not room for all, a part more on others is as bad as 5 mm; where there is, none may lie so
        const bool tight = lying(); auto amiss = [&]() { const int n = lying(); double d = s.knots() + 5 * n; for( int i : mobile ) d += ache( i ); return pair{ !tight && n, d }; };
        const vector<V> at = s.at; const vector<double> ang = s.ang; const Units all = units; const auto worth = amiss();
        if( claim( s2 ) )
        {
            settle( s2 ); shove( s2, true ); if( lying() ) settle( s2 ); tighten( s2 );
            std::fill( held.begin(), held.end(), 0 ); if( !( amiss() < worth ) ) { units = all; back( at, ang ); }
        }
    };

    if( P["moves"] > 0 )
    {
        const double span = hypot( home.nx, home.ny ) * home.step, cold = P["cold"], each = P["moves"];
        // To begin with each beside what it belongs to, or beside a fixed pad of its nets
        vector<int> order = mobile; shuffle( order.begin(), order.end(), rnd ); vector<char> placed( parts.size() );
        for( size_t i = 0; i < parts.size(); i++ ) placed[i] = !parts[i].free || parts[i].step;
        for( int i : mobile ) if( parts[i].step )   // to the angle nearest to its own that it may have
        {
            double a = 0; for( double b : parts[i].angles ) if( fabs( remainder( b - parts[i].a, 360 ) ) < fabs( remainder( a - parts[i].a, 360 ) ) ) a = b;
            who = { i }; to = { turnedTo( i, a ) }; turn = { a }; s.move( who, to, turn );
        }
        mends = P["keep"]; for( int i : mobile )   // one that lies on another that stays was put there by somebody
            if( const V p = parts[i].at; board.at( p ) > 0 || ( !areas.empty() && none_of( areas.begin(), areas.end(), [&]( auto& q ) { return inside( q, p ); } ) ) ) mends = false;
        s.mends = mends; if( mends ) s.sums();
        if( !mends ) for( int round = 0; round < 6; round++ ) for( int i : order ) if( !placed[i] && units.of[i] < 0 )
        {
            V sum = { 0, 0 }; double w = 0;
            for( int t : parts[i].terms ) for( auto [a, b] : { array<int, 2>{ terms[t].a, terms[t].b }, array<int, 2>{ terms[t].b, terms[t].a } } )
                if( pads[a].part == i && placed[pads[b].part] ) { sum.x += 5 * terms[t].w * s.px[b]; sum.y += 5 * terms[t].w * s.py[b]; w += 5 * terms[t].w; }
            if( w == 0 ) for( int n : parts[i].nets ) if( nets[n].pads.size() < 12 ) for( int k : nets[n].pads ) if( placed[pads[k].part] ) { sum.x += s.px[k]; sum.y += s.py[k]; w++; }
            if( w == 0 && round < 5 ) continue;
            V p; int tries = 0;
            do p = w && tries < 200 ? V{ sum.x / w + G( 2 + tries * 0.1 ), sum.y / w + G( 2 + tries * 0.1 ) } : V{ home.x0 + U() * home.nx * home.step, home.y0 + U() * home.ny * home.step }; while( home.at( p ) > 0 && ++tries < 2000 );
            who = { i }; to = { { snap( p.x ), snap( p.y ) } }; turn = { parts[i].angles[rnd() % parts[i].angles.size()] }; s.move( who, to, turn ); placed[i] = 1;
        }
        for( size_t q = 0; q < units.members.size(); q++ ) if( !units.members[q].empty() )
        {
            const int i = units.members[q][0], h = parts[i].head; int b = parts[h].pads[0]; double w = 0; for( int t : parts[i].terms ) if( pads[terms[t].a].part == i && pads[terms[t].b].part == h && terms[t].w > w ) { w = terms[t].w; b = terms[t].b; }
            auto [p, a] = pose( i, { s.px[b] + G( parts[i].r ), s.py[b] + G( parts[i].r ) }, 90 * ( rnd() % 4 ) );
            if( mends )   // the place that most of them have already
            {
                int most = -1; for( int j : units.members[q] )
                {
                    auto [v, t] = pose( j, parts[j].at, parts[j].a ); int n = 0;
                    for( int k : units.members[q] ) { auto [u, z] = pose( k, parts[k].at, parts[k].a ); n += hypot( u.x - v.x, u.y - v.y ) < 0.3 && fabs( remainder( z - t, 360 ) ) < 1; }
                    if( n > most ) { most = n; p = v; a = t; }
                }
            }
            units.at[q] = p; units.ang[q] = a; who.clear(); to.clear(); turn.clear(); spread( q, p, a ); carry(); s.move( who, to, turn );
        }
        auto straight = [&]( long k, double f ) { s.hard = 0.15 + 2.5 * f * f; if( k % ( 200 * (long) movers.size() + 1 ) == 0 ) s.sums(); };
        if( !mends ) walk( s, each, P["hot"], cold, 0.1 * span, 0.25, false, straight );

        // Units of several kinds: chips whose lines leave to the same side are alike
        int kinds = P["kinds"]; if( !kinds ) kinds = array<int, 4>{ 1, 1, 2, 3 }[seed % 4];
        if( mends ) kinds = 1;
        map<int, vector<int>> chips; for( int i : mobile ) if( units.of[i] >= 0 ) chips[parts[parts[i].head].kin].push_back( parts[i].head );
        size_t many = 0; for( auto& [k, v] : chips ) { std::sort( v.begin(), v.end() ); v.erase( unique( v.begin(), v.end() ), v.end() ); many = max( many, v.size() ); }
        kinds = max( 1, min( kinds, (int) many / 4 ) );
        if( kinds > 1 )
        {
            for( auto& [kin, all] : chips ) if( (int) all.size() >= 4 * kinds )
            {
                vector<double> way; vector<int> of( all.size() );
                for( int h : all )
                {
                    V sum = { 0, 0 }; auto ours = [&]( int k ) { const int p = pads[k].part; return p == h || parts[p].head == h; };
                    for( int e = 0; e < NE; e++ ) if( s.enet[e] >= 0 ) if( auto [a, b] = s.ends[e]; ours( a ) != ours( b ) )
                    { const double d = ours( a ) ? 1 : -1, x = d * ( s.bx[e] - s.ax[e] ), y = d * ( s.by[e] - s.ay[e] ), l = hypot( x, y ) + 1e-6; sum.x += x / l; sum.y += y / l; }
                    V v = turned( sum, -s.ang[h] ); way.push_back( atan2( v.y, v.x ) );
                }
                vector<double> mid; for( int c = 0; c < kinds; c++ ) mid.push_back( 2 * M_PI * c / kinds );
                for( int round = 0; round < 20; round++ )
                {
                    for( size_t k = 0; k < all.size(); k++ ) { double best = 9; for( int c = 0; c < kinds; c++ ) if( double d = fabs( remainder( way[k] - mid[c], 2 * M_PI ) ); d < best ) { best = d; of[k] = c; } }
                    for( int c = 0; c < kinds; c++ ) { V v = { 0, 0 }; for( size_t k = 0; k < all.size(); k++ ) if( of[k] == c ) { v.x += cos( way[k] ); v.y += sin( way[k] ); } if( v.x || v.y ) mid[c] = atan2( v.y, v.x ); }
                }
                for( size_t k = 0; k < all.size(); k++ ) units.kind[all[k]] = of[k];
            }
            units.sort( kinds ); walk( s, each * 0.4, 1.5, cold, 1.5, 0.1, false, straight );
        }
        if( P["fine"] > 0 )
        {
            Laid w( s ); double said = 0; w.mends = mends; w.rows.assign( parts.size(), 0 );
            for( int i : mobile ) for( size_t j = 0; j < parts.size() && w.rows[i] < 2; j++ ) if( const Part &p = parts[i], &q = parts[j]; (int) j != i && p.kin == q.kin && p.side == q.side && fabs( remainder( p.a - q.a, 180 ) ) < 0.1 )
            { const V v = { fabs( q.at.x - p.at.x ), fabs( q.at.y - p.at.y ) }; w.rows[i] += min( v.x, v.y ) < 0.05 && max( v.x, v.y ) < 4 * p.r + 1; }
            for( int i : mobile ) w.away += w.left( i );
            walk( w, P["fine"], P["warm"] * ( mends ? 0.3 : 1 ), cold, 1, units.kinds > 1 ? 0.55 : 0.65, true, [&]( long k, double f )
            {
                w.hard = 1 + 4 * f; if( k && f < said + 0.066 ) return;
                said = f; const double more = pow( P["firm"], min( f, 1.0 ) ); w.cS = P["share"] * more; w.cW = P["wall"] * more; w.again();
                if( test ) cerr << k << ": " << w.cost() << " length " << w.length << " vias " << w.vias << " shared " << w.shared << " walls " << w.walls << " over " << w.over << " near " << w.term << " at " << now() - began << " s\n";
            } );
            finish( w );
        }
        else finish( s );
        s.sums();
    }
    Result r; r.at = s.at; r.ang = s.ang; r.unit.assign( parts.size(), "-" ); r.kinds = units.kinds;
    for( int i : mobile ) if( units.of[i] >= 0 ) r.unit[i] = to_string( units.of[i] / units.kinds ) + "." + to_string( units.of[i] % units.kinds ); else if( units.alone[i] ) r.unit[i] = "single";
    Laid w( s ); w.cS *= P["firm"]; w.cW *= P["firm"]; for( int k = 0; k < 3; k++ ) w.again();
    int walled = 0, bad = 0, alone = 0; for( size_t k = 0; k < pads.size(); k++ ) if( !pads[k].spots.empty() && nets[pads[k].net].plane && s.way( k ) < 0 ) walled++;
    double strained = 0; for( size_t t = 0; t < terms.size(); t++ ) strained += s.strain( t );
    string names; for( int i : mobile ) { alone += units.alone[i]; if( s.overlap( i ) > 1e-3 ) { bad++; names += " " + parts[i].name; } }
    s.hard = w.hard = 1; r.cost = w.cost() + 1000 * bad + ALONE * alone;
    ostringstream o; o.precision( 6 );
    for( auto [name, v] : { pair<const char*, double>{ "cost", r.cost }, { "wire", s.wire }, { "crossings", s.cross }, { "blocked", s.blocks }, { "walled", walled }, { "near", s.term }, { "strained", strained }, { "length", w.length }, { "vias", w.vias }, { "shared", w.shared }, { "walls", w.walls },
          { "in_line", w.neat }, { "kept", mends }, { "kinds", units.kinds }, { "single", alone }, { "seconds", now() - began } } ) o << "figure " << name << " " << v << "\n";
    o << "figure lying " << bad << names << "\n"; r.figures = o.str(); return r;
}

int main( int argc, char** argv )
{
    if( argc < 3 ) { cerr << "kicad-placer BOARD RESULT [key=value ...]\n"; return 1; }
    for( int i = 3; i < argc; i++ )
    {
        string a = argv[i]; size_t k = a.find( '=' );
        if( k == string::npos || !P.count( a.substr( 0, k ) ) ) { cerr << "unknown option " << a << "\n"; return 1; }
        P[a.substr( 0, k )] = stod( a.substr( k + 1 ) );
    }
    now(); read( argv[1] ); fields();
    if( !clear.empty() ) { State s; for( int i : mobile ) for( auto& p : clear ) for( int side : { 0, 1 } ) for( auto& y : s.yard[side][i] ) for( auto& c : convex( p ) ) parts[i].leaves |= !parts[i].step && shared( y, c ) > 1e-3; }
    {
        // Most nets' sizes, for the raster
        map<double, int> w, c, v; for( auto& n : nets ) if( n.pads.size() > 1 ) { w[n.width]++; c[n.clear]++; v[n.via]++; }
        auto most = []( map<double, int>& m, double other ) { int k = 0; for( auto [x, y] : m ) if( y > k ) { k = y; other = x; } return other; };
        WIDTH = most( w, 0.2 ); CLEAR = most( c, 0.2 ); VIA = most( v, 0.6 ); PITCH = WIDTH + CLEAR;
        STEP = max( PITCH / 2, 0.15 ); NX = board.nx * board.step / STEP + 1; NY = board.ny * board.step / STEP + 1; NXY = NX * NY;
        for( int l = 0; l < NL; l++ ) if( tracks[l] ) signalLayers.push_back( l );
    }
    const int threads = P["threads"] ? P["threads"] : max( 1, omp_get_num_procs() / 2 ), seeds = P["moves"] == 0 ? 1 : P["seeds"] ? P["seeds"] : threads;
    vector<Result> all( seeds );
    #pragma omp parallel for schedule( dynamic ) num_threads( threads )
    for( int k = 0; k < seeds; k++ ) all[k] = anneal( (int) P["seed"] + k );
    sort( all.begin(), all.end(), []( const Result& a, const Result& b ) { return a.cost < b.cost; } );
    for( int k = 0; k < seeds; k++ )
    {
        ofstream o( string( argv[2] ) + ( seeds > 1 ? "." + to_string( k + 1 ) : "" ) ); o.precision( 9 );
        for( int i : mobile ) o << "part " << i << " " << all[k].at[i].x << " " << all[k].at[i].y << " " << all[k].ang[i] << " " << parts[i].name << " " << all[k].unit[i] << " " << parts[i].head << "\n";
        o << all[k].figures;
    }
    cerr << mobile.size() << " of " << parts.size() << " parts may move, " << NE << " lines, " << terms.size() << " belong somewhere; costs (kinds)";
    for( auto& r : all ) cerr << " " << round( r.cost ) << " (" << r.kinds << ")";
    cerr << "\n" << all[0].figures;
}
