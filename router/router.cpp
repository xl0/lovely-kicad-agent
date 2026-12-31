// Batch router: all nets at once on a grid, by negotiated congestion (PathFinder). Nets may first share room, which gets dearer
// each round until they no longer do. Text in, text out, no libraries; it knows nothing of KiCad.
//
//   g++ -O2 -fopenmp -std=c++20 -o kicad-router router.cpp;  kicad-router SNAPSHOT RESULT [key=value ...]
//
// Options and their defaults are in P. seconds=: for the rounds, tidy=: for making it better; it ends after 10/9 of both, reading aside,
// or half as long again if very many nets are still in each other's way after the rounds.
// threads=N: without it, half of the CPUs that the process may use.
//
// Snapshot, a line each, mm:
//   snapshot VERSION               the first line. A change of the format changes the number (see VERSION)
//   grid STEP X0 Y0 X1 Y1          layer NAME ROUTABLE COST PREFER(h|v|-)       (in order: 0, 1, ...)
//   class ID WIDTH VIA DRILL       width CLASS LAYER MM    where a layer has another one
//   clr A B TT TV VT VV            what is laid of class A from what is of B: track from track, track from via, via from track, via from via.
//                                  From the via's edge; where its hole wants more, that. h2h MM: between holes
//   keep Q CLASS TRACK VIA         the same from something there that has rules Q. None given: no matter
//   net ID CLASS NAME
//   obs NET LAYERS KIND Q RADIUS N X Y ...   what is in the way. NET 0: of all. LAYERS a bit mask. KIND t: of tracks, v: of vias,
//                                  b: both. Q: see keep, t or v: a track or via of the net's class, 0: itself only. One point, a line, or a polygon, RADIUS thicker
//   hole X Y R MM                  MM: how far other holes have to stay
//   paste RADIUS N X Y ...         a pad with solder paste, which runs into holes that are too near: vias are moved away once all is laid, for paste= MM
//                                  if there is any other place, for better= MM if that costs no more than half a mm of track
//   term NET CLUSTER LAYERS X Y N X Y ...   where a net can be reached: X Y preferred, the polygon allowed. CLUSTER: already joined
//   spokes NET X Y GAP N ANGLE     the pad there joins pours by N spokes at least, first at ANGLE; 0: solid, -1: not at all
//   pour NET LAYER CLASS PRIORITY N X Y ...   outline of a zone. CLASS: its least width and its clearance, via 0. The router fills it
//                                  itself, around what it lays, and joins pads and pieces that this cuts off
//   region ID LAYERS REACH N X Y ...   ID from 1; more lines of an ID are more parts, or holes. Regions of a layer don't overlap. REACH: its
//                                  rules hold for what t: touches it, i: is all inside, b: rather both, take care
//   in CLASS PLACE CLASS           what a class is like in a region, or (PLACE: number of regions + 1) where it must keep to all
//   neck CLASS CLASS               the second, narrower, is for the first few mm from pads that the first can't reach
//   apart CLASS CLASS MM           more than clr between tracks, not to pads
//   laid NET N X Y LAYER ...       corners, in cells, of a path of an earlier result: stays if it still fits
//   soft NET GROUP                 what is laid of it (obs with Q t or v) may be crossed where there is no other way: then all of the GROUP
//                                  is taken as gone, and the result says so
//   bundle GAP NET X Y X Y ...     these from the first to the second place side by side, in this order, on the one layer that takes tracks, GAP mm apart where
//                                  there is room; more lines are other orders or fewer nets, to choose from. Nothing else is laid then: `aside NET`: no place
//   swap NET FIRST LAST            the net may choose: pads whose obs have a number from FIRST to LAST as their net are places for it to end, if it has terms
//                                  there. One net each. Each such pad has a number of its own, which is no net to lay
//   dear PIECE NET LAYER COST N X Y ...     filled copper of NET that others had better leave whole: a mm of their track in it costs COST mm, a via as much as
//                                  1 mm there. COST 1: only to tell, after the rounds, how much of it the tracks of others cut. More lines of a PIECE are holes in it
//   guide NET LAYER WIDTH N X Y ...         stay within WIDTH of this line, on LAYER (-1: any); more lines of a net add up
//
// Options of note: gentle=1: what is `laid` stays, and what is open finds room by few others giving way. loose=MM: with that, a change stands that is
// worse by up to so much, or leaves another line open for this one; the best that was met is the result.
//
// Result, a line each; NET as in the snapshot, names with _ for a space, mm:
//   track NET LAYER WIDTH X Y X Y     via NET DIAMETER DRILL X Y
//   laid ...                          for the next snapshot
//   open NET LINES no-way|no-room|no-time X Y ...   no-way: not even across the others' new lines. X Y: where a search began in vain
//                                  no-time: not looked for to the end
//   far NET MM VIAS STRAIGHT           with far=TIMES: a line whose way was longer than so many times the straight one, and by 30 mm at least: left open
//   unfit NET [X Y]                   what was `laid` of it does not fit past what is fixed, first at X Y, or does not join it on the grid: it was laid anew
//   clash X Y NAME NAME ...           there the first had no room, as the others wanted it too
//   crossed GROUP X Y NAME ...        the group has to go, for these nets; X Y: a place of the first one
//   vias NET HAS LEAST MM             with the others as they lie the net could do with LEAST vias, and MM more of track
//   unasked N                         for so many nets there was no time to find that out
#include <algorithm>
#include <array>
#include <atomic>
#include <bit>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <queue>
#include <random>
#include <set>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>
#include <omp.h>
#include <sys/mman.h>

using namespace std;
const int VERSION = 3;
typedef vector<pair<double, double>> Poly;
typedef uint32_t Cell;   // x + y * nx, and for a state + layer * nxy

struct Class { double w, via, drill; int neck = -1; vector<double> wide; /* by layer */ vector<int> in; /* by place, the first is itself */
    vector<double> least, most; /* by layer, and last for vias: half the size where it's smallest and largest */
    vector<double> written; /* what is laid: by layer, via, drill. The others say what room it gets, more on borders */ };
struct Piece { int layer; double width, ax, ay, bx, by; };   // of a track, as it is written
struct Term { vector<vector<Cell>> ends; /* by pour: where its spokes meet it */ int cluster; unsigned layers; double x, y; Poly poly; vector<Cell> cells; double gap = 0, angle = 0; int spokes = 0; bool necked = false; vector<Piece> neck; };
struct Pour { int layer, cls, priority; Poly outline; vector<Cell> cells; vector<pair<Cell, uint32_t>> blocks; /* the same, a bit for each cell */ };
struct Path { vector<Cell> states; };
struct Net
{
    int id, cls, first = 1, last = 0;   // the numbers of pads which it may choose from
    bool may( int owner ) const { return !owner || owner == id || ( owner >= first && owner <= last ); }
    bool passes( int here, int next ) const { return here != next && here >= first && here <= last; }   // beside a pad it may choose: there it ends
    string name; vector<Term> terms; vector<Path> paths; int open = 0, clusters = 0;
    vector<pair<int, vector<Cell>>> marks;   // which counters it raised
    struct Guide { int layer; double w; Poly line; }; vector<Guide> guides;
    vector<Pour> pours;
    bool touched = false;     // laid anew in this run
    bool hopeless = false;    // no way even across others
    bool late = false;        // open, as there was no time
    vector<Cell> stuck;   // where a search began that found nothing
    double hop = 1;       // times the price of a via: as many times as it is wider than most, from twice on. A wide line carries current, and thin ones find another way sooner
};

const auto began = chrono::steady_clock::now();
double now() { return chrono::duration<double>( chrono::steady_clock::now() - began ).count(); }
double stopAt = 1e30;   // no search goes on after that

double STEP, X0, Y0; int NX, NY, NXY, NL;
struct Dear { int piece, net, layer; double cost; Poly p; }; vector<Dear> dear; vector<array<double, 2>> dearOf = { { 0, 0 } };   // [k]: its net, and what a mm costs more there
vector<vector<uint8_t>> dearAt, cutAt;   // by layer and cell: which, 0: none; what costs, and all. Empty if there is nothing
vector<double> layerCost; vector<char> layerPref, layerRoutable; vector<string> layerName;
enum { TT, TV, VT, VV };
vector<char> used;   // the classes of nets that have ends, of their zones and necks: the others have no maps of `owner` and `field`
vector<Class> classes; int C;   // the first C have maps, the others tell what these are like in places
array<vector<vector<double>>, 4> clr, apart; double H2H = 0.25;   // apart: clr, or more between what is laid here
vector<Net> nets; map<int, int> netIndex;
vector<vector<float>> toll;   // by class and cell: what a via there costs more, as its hole is near a pad with solder paste. Empty: nothing anywhere
bool tolled = false;   // not before all is laid: it is not worth a line
bool anew = false;     // a net with zones looks for a better place for its vias that pay toll, at the price of a via in the rounds
map<string, double> P = { { "via", 4 }, { "iters", 300 }, { "pres", 0.1 }, { "grow", 1.5 }, { "hist", 2 }, { "bend", 0.15 }, { "against", 1.25 },
    { "margin", 0.001 }, { "polish", 1 }, { "tidy", 10 }, { "ripped", 10 }, { "loose", 0 }, { "far", 0 }, { "gentle", 0 }, { "seed", 1 }, { "guide", 4 }, { "greed", 1.1 }, { "wide", 4 }, { "most", 4 }, { "threads", 0 }, { "apart", 20 }, { "seconds", 600 }, { "quiet", 0 }, { "neat", 4 }, { "calm", 4 }, { "paste", 0.1 }, { "better", 0.15 } };

// What the way through a cell costs more, as it cuts copper of another net that is to stay whole: for each mm, or on all layers for a via
inline double dearness( int net, int l, uint32_t q ) { const int k = dearAt[l][q]; return k && dearOf[k][0] != net ? dearOf[k][1] : 0; }
inline double dearVia( int net, uint32_t q ) { double c = 0; for( auto& m : dearAt ) if( const int k = m[q]; k && dearOf[k][0] != net ) c += dearOf[k][1]; return c; }
inline double cx( int x ) { return X0 + x * STEP; }
inline double cy( int y ) { return Y0 + y * STEP; }
double segDist2( double px, double py, double ax, double ay, double bx, double by )
{
    double dx = bx - ax, dy = by - ay, l = dx * dx + dy * dy, t = l > 0 ? ( ( px - ax ) * dx + ( py - ay ) * dy ) / l : 0;
    t = max( 0.0, min( 1.0, t ) );
    double ex = px - ax - t * dx, ey = py - ay - t * dy;
    return ex * ex + ey * ey;
}
bool inside( const Poly& p, double x, double y )
{
    bool in = false;
    for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ )
        if( ( p[i].second > y ) != ( p[j].second > y )
            && x < ( p[j].first - p[i].first ) * ( y - p[i].second ) / ( p[j].second - p[i].second ) + p[i].first )
            in = !in;
    return in;
}
double dist( const Poly& p, double x, double y )
{
    if( p.size() > 2 && inside( p, x, y ) ) return 0;
    double d = 1e30;
    for( size_t i = 0; i < p.size(); i++ )
        d = min( d, segDist2( x, y, p[i].first, p[i].second, p[( i + 1 ) % p.size()].first, p[( i + 1 ) % p.size()].second ) );
    return sqrt( d );
}
template <class F> void cellsNear( const Poly& p, double r, F f )   // f( cell ) for centers closer than r, for some more than once
{
    if( p.size() > 2 )
    {
        double top = 1e30, bottom = -1e30; for( auto& q : p ) { top = min( top, q.second ); bottom = max( bottom, q.second ); }
        vector<double> cuts;
        for( int y = max( 0, (int) ceil( ( top - Y0 ) / STEP ) ); y <= min( NY - 1, (int) floor( ( bottom - Y0 ) / STEP ) ); y++ )
        {
            cuts.clear(); double v = cy( y );
            for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ )
                if( ( p[i].second > v ) != ( p[j].second > v ) ) cuts.push_back( ( p[j].first - p[i].first ) * ( v - p[i].second ) / ( p[j].second - p[i].second ) + p[i].first );
            sort( cuts.begin(), cuts.end() );
            for( size_t i = 0; i + 1 < cuts.size(); i += 2 )
                for( int x = max( 0, (int) ceil( ( cuts[i] - X0 ) / STEP ) ); x <= min( NX - 1, (int) floor( ( cuts[i + 1] - X0 ) / STEP ) ); x++ ) f( (Cell) ( x + y * NX ) );
        }
        if( r > 0 ) for( size_t i = 0; i < p.size(); i++ ) cellsNear( Poly{ p[i], p[( i + 1 ) % p.size()] }, r, f );
        return;
    }
    double x0 = 1e30, y0 = 1e30, x1 = -1e30, y1 = -1e30;
    for( auto& [x, y] : p ) { x0 = min( x0, x ); y0 = min( y0, y ); x1 = max( x1, x ); y1 = max( y1, y ); }
    int a = max( 0, (int) ceil( ( x0 - r - X0 ) / STEP ) ), b = min( NX - 1, (int) floor( ( x1 + r - X0 ) / STEP ) );
    int c = max( 0, (int) ceil( ( y0 - r - Y0 ) / STEP ) ), d = min( NY - 1, (int) floor( ( y1 + r - Y0 ) / STEP ) );
    for( int y = c; y <= d; y++ )
        for( int x = a; x <= b; x++ )
            if( double e = dist( p, cx( x ), cy( y ) ); e < r || ( r == 0 && e == 0 ) ) f( (Cell) ( x + y * NX ) );
}

// Static: who may be here. 0 all, n only net n, -1 nobody. Per class: one map per layer for tracks, then one for vias
vector<vector<int>> owner;
// Same index: all else that a search asks of a cell, in one word. By bit: steps from here that are closed, by direction, as they pass something fixed too
// closely though both ends don't, or lead over the edge; whether owner isn't 0; whether it is -1; from TAKEN on how many nets are in the way
// here; from RAISED on how often it was contested.
// These cells, and all that a search has of its own, lie by blocks of 4 x 4, so that neighbours are mostly in one line of the cache: `tiled` from a
// Cell, `flat` back
vector<vector<uint32_t>> field; const uint32_t OWNED = 1 << 8, FIXED = 1 << 9, TAKEN = 1 << 10, RAISED = 1 << 21;
int BX, BY, BXY, NT; vector<Cell> tiled, flat; int hop[16][8];   // blocks, cells of a layer in them; a step from a place in a block
const int DX[8] = { 1, 1, 0, -1, -1, -1, 0, 1 }, DY[8] = { 0, 1, 1, 1, 0, -1, -1, -1 };
void setTiles()
{
    BX = ( NX + 3 ) / 4; BY = ( NY + 3 ) / 4; BXY = BX * BY; NT = BXY * 16; tiled.resize( NXY ); flat.assign( NT, 0 );
    for( int y = 0; y < NY; y++ ) for( int x = 0; x < NX; x++ ) { const Cell t = ( x / 4 + y / 4 * BX ) * 16 + y % 4 * 4 + x % 4; tiled[x + y * NX] = t; flat[t] = x + y * NX; }
    for( int i = 0; i < 16; i++ ) for( int d = 0; d < 8; d++ )
    {
        const int x = i % 4 + DX[d] + 4, y = i / 4 + DY[d] + 4; hop[i][d] = ( x / 4 - 1 + ( y / 4 - 1 ) * BX ) * 16 + y % 4 * 4 + x % 4 - i;
    }
}
inline uint32_t takenOf( uint32_t w ) { return w / TAKEN % ( RAISED / TAKEN ); }
inline uint32_t& word( int map, Cell q ) { return field[map][tiled[q]]; }
inline uint32_t taken( int map, Cell q ) { return takenOf( word( map, q ) ); }
inline int trackMap( int c, int l ) { return c * ( NL + 1 ) + l; }
inline int viaMap( int c ) { return c * ( NL + 1 ) + NL; }

// Regions, where other rules hold. A place is 0: outside, a region, or BORDER: neither all in nor all out, or not surely, where the
// strictest of all hold; what is laid is cut in pieces there, so that each has one place. BORDER is some 1.5 steps wide at least,
// so no step goes from one place to another past it
struct Region { unsigned mask; char reach; vector<Poly> parts; }; vector<Region> regions;   // [0] is not used
struct Ground { vector<uint8_t> in, near; /* the region, and what is across its outline: 0, a region, or BORDER: several */ vector<uint16_t> off; /* um to the outline, FAR: more */ };
vector<Ground> grounds; vector<int> groundOf;   // layers with the same regions share one
int BORDER = 0; const uint16_t FAR = 65535;
int placeOn( const Ground& g, Cell q, double least, double most )
{
    int in = g.in[q], other = g.near[q]; double off = g.off[q] / 1e3;
    if( g.off[q] == FAR || off >= most + 1.5 * STEP ) return in;
    if( in && other ) return BORDER;
    int r = in ? in : other; if( r == BORDER ) return BORDER;
    char reach = regions[r].reach;
    if( reach == 't' && ( in || off < least ) ) return r;
    if( reach == 'i' && ( !in || off < least ) ) return 0;
    return BORDER;
}
// A via is in places on all layers: such a combination has a number too. From 0 to BORDER they are those of tracks, with 0 on layers that
// lack the region, and more follow
vector<vector<int>> combos; int PLACES = 1;
// The place of each cell for tracks of a class on a layer, or its vias; classes as wide share one. By tile: bits of the places in it
const int TILE = 32; struct Places { vector<uint8_t> at; vector<uint64_t> in; }; vector<Places> placeMaps; vector<int> placesOf;   // by index of owner
inline int trackPlace( int c, int l, Cell q ) { return BORDER ? placeMaps[placesOf[trackMap( c, l )]].at[q] : 0; }
inline int viaPlace( int c, Cell q ) { return trackPlace( c, NL, q ); }
// What a place, of a via perhaps, is on a layer
int onLayer( int place, int l ) { return BORDER ? combos[place][groundOf[l]] : 0; }
void mapPlaces()   // once the grounds are there
{
    map<vector<int>, int> comboOf; const int G = grounds.size();
    combos.assign( BORDER + 1, vector<int>( G, 0 ) ); combos[BORDER].assign( G, BORDER );
    for( int l = 0; l < NL; l++ ) for( int r = 1; r < BORDER; r++ ) if( regions[r].mask >> l & 1 ) combos[r][groundOf[l]] = r;
    for( int r = 0; r < BORDER; r++ ) comboOf.insert( { combos[r], r } );
    map<tuple<int, double, double>, int> known;
    for( int c = 0; c < C; c++ ) for( int l = 0; l <= NL; l++ )
    {
        const double least = classes[c].least[l], most = classes[c].most[l];
        auto [f, isNew] = known.insert( { { l < NL ? groundOf[l] : -1, least, most }, (int) placeMaps.size() } ); placesOf.push_back( f->second );
        if( !isNew ) continue;
        Places m; m.at.resize( NXY ); m.in.assign( ( NX / TILE + 1 ) * ( NY / TILE + 1 ), 0 ); vector<int> at( G ), last; int same = 0;
        for( Cell q = 0; q < (Cell) NXY; q++ )
        {
            int p = 0;
            if( l < NL ) p = placeOn( grounds[groundOf[l]], q, least, most );
            else
            {
                for( int g = 0; g < G; g++ ) at[g] = placeOn( grounds[g], q, least, most );
                if( at != last )
                {
                    last = at; same = BORDER;
                    if( find( at.begin(), at.end(), BORDER ) == at.end() )
                    {
                        auto [k, isNew] = comboOf.insert( { at, (int) combos.size() } ); same = k->second;
                        if( isNew ) combos.push_back( at );
                    }
                }
                p = same;
            }
            if( p > 63 ) { cerr << "too many regions\n"; exit( 2 ); }
            m.at[q] = p; m.in[q % NX / TILE + q / NX / TILE * ( NX / TILE + 1 )] |= uint64_t( 1 ) << p;
        }
        placeMaps.push_back( move( m ) );
    }
    PLACES = combos.size();
}
// Which places there are within r of a cell, and perhaps more; as bits
uint64_t placesNear( int map, Cell q, double r )
{
    const Places& m = placeMaps[placesOf[map]]; const int n = (int) ceil( r / STEP ) + 1, x = q % NX, y = q / NX; uint64_t in = 0;
    for( int Y = max( 0, y - n ) / TILE; Y <= min( NY - 1, y + n ) / TILE; Y++ ) for( int X = max( 0, x - n ) / TILE; X <= min( NX - 1, x + n ) / TILE; X++ ) in |= m.in[X + Y * ( NX / TILE + 1 )];
    return in;
}
void claim( int map, Cell c, int net )
{
    int& o = owner[map][c];
    if( net == 0 || ( o != 0 && o != net ) ) o = -1; else o = net;
    word( map, c ) |= o < 0 ? OWNED | FIXED : OWNED;
}

// Offsets of a disc, half: around the middle of four cells; step: only those that the disc one step back, at -X, -Y, lacks,
// and for a diagonal step what of the half disc between (from 0, 0 to 1, 1) neither has
struct Stamp { vector<pair<int, int>> d; };
thread_local map<pair<int, int>, Stamp> discs;   // by radius in um/10 and what of the above
const Stamp& disc( double r, int half )
{
    auto& s = discs[{ (int) lround( r * 1e4 ), half }];
    if( s.d.empty() && half > 1 )
    {
        auto in = [&]( int x, int y ) { return ( !x && !y ) || hypot( x, y ) * STEP < r; };
        if( half == 2 ) { for( auto [x, y] : disc( r, 1 ).d ) if( !in( x, y ) && !in( x - 1, y - 1 ) ) s.d.push_back( { x, y } ); }
        else { int X = ( half - 3 ) % 3 - 1, Y = ( half - 3 ) / 3 - 1; for( auto [x, y] : disc( r, 0 ).d ) if( !in( x + X, y + Y ) ) s.d.push_back( { x, y } ); }
        if( s.d.empty() ) s.d.push_back( { 0, 0 } );
    }
    if( s.d.empty() )
    {
        double h = half ? 0.5 : 0; int n = (int) ceil( r / STEP ) + 1;
        for( int y = -n; y <= n; y++ ) for( int x = -n; x <= n; x++ )
            if( hypot( x - h, y - h ) * STEP < r ) s.d.push_back( { x, y } );
        if( s.d.empty() ) s.d.push_back( { 0, 0 } );
    }
    return s;
}
thread_local vector<uint32_t> seen; thread_local uint32_t seenId = 0;

// How far it is from what is laid of a class in a place, a via or a track on layer L, to where a track (on l) or via (l == NL) of class c in another place may be
double reach( const Class& mine, bool via, int L, int place, int c, int l, int there )
{
    const Class &a = classes[mine.in[place]], &b = classes[classes[c].in[there]];
    const double t = l < NL ? b.wide[l] / 2 : b.via / 2;
    static const double m0 = P["margin"];
    auto gap = [&]( int kind, int k ) { return apart[kind][mine.in[onLayer( place, k )]][classes[c].in[onLayer( there, k )]] + m0; };
    if( !via ) return a.wide[L] / 2 + t + gap( l == NL ? TV : TT, L );
    if( l < NL ) return a.via / 2 + t + gap( VT, l );
    double most = 0; for( int k = 0; k < NL; k++ ) most = max( most, gap( VV, k ) );
    return max( a.via / 2 + t + most, a.drill / 2 + b.drill / 2 + H2H );
}

void mark( Net& n )   // raise the counters around what the net has
{
    n.marks.clear(); seen.resize( NXY );
    vector<double> known;
    for( int c = 0; c < C; c++ ) if( used[c] )
    {
        for( int l = 0; l <= NL; l++ )
        {
            const int theirs = l == NL ? PLACES : BORDER + 1; known.assign( ( NL + 1 ) * PLACES * PLACES, -1 );
            seenId++;
            vector<Cell> out;
            // Around a cell, but for step 0 without what the one before has
            auto put = [&]( Cell q, bool via, int L, int place, Cell last, bool step )
            {
                const int x = q % NX, y = q / NX, ox = last % NX, oy = last / NX;
                double widest = 0; const int first = ( ( via ? NL : L ) * PLACES + place ) * PLACES;
                for( int there = 0; there < theirs; there++ ) { double& r = known[first + there]; if( r < 0 ) r = reach( classes[n.cls], via, L, place, c, l, there ); widest = max( widest, r ); }
                const int m = trackMap( c, l ); const uint64_t in = BORDER ? placesNear( m, q, widest ) : 1; const uint8_t* at = in & ( in - 1 ) ? placeMaps[placesOf[m]].at.data() : nullptr;
                for( int there = 0; there < theirs; there++ ) if( in >> there & 1 )
                {
                    auto stamp = [&]( int x, int y, int half, bool flip )
                    {
                        for( auto [dx, dy] : disc( known[first + there], half ).d )
                        {
                            int X = x + ( flip ? 1 - dx : dx ), Y = y + dy;
                            if( X < 0 || Y < 0 || X >= NX || Y >= NY ) continue;
                            Cell q = X + Y * NX;
                            if( seen[q] == seenId || ( at && at[q] != there ) ) continue;
                            seen[q] = seenId; out.push_back( q );
                        }
                    };
                    if( !step ) stamp( x, y, 0, false );
                    else
                    {
                        stamp( x, y, 3 + ( x - ox + 1 ) + 3 * ( y - oy + 1 ), false );
                        if( ox != x && oy != y ) stamp( min( x, ox ), min( y, oy ), 2, ( x > ox ) != ( y > oy ) );
                    }
                }
            };
            for( auto& p : n.paths )
                for( size_t i = 0, before = 0; i < p.states.size(); i++ )
                {
                    int L = p.states[i] / NXY; Cell q = p.states[i] % NXY;
                    bool via = i && p.states[i - 1] / NXY != (Cell) L;
                    if( via ) put( q, true, 0, viaPlace( n.cls, q ), q, false );
                    if( ( l == L || l == NL ) && layerRoutable[L] )
                    {
                        const int place = trackPlace( n.cls, L, q );
                        put( q, false, L, place, i ? p.states[i - 1] % NXY : q, i && !via && place == (int) before );
                        before = place;
                    }
                }
            // A pad that it chose is taken on all of the pad's layers
            if( l < NL && layerRoutable[l] && n.first <= n.last ) for( auto& p : n.paths ) for( Cell s : { p.states[0], p.states.back() } )
                if( const int o = owner[trackMap( n.cls, s / NXY )][s % NXY]; o >= n.first && o <= n.last && owner[trackMap( n.cls, l )][s % NXY] == o )
                    put( s % NXY, false, l, trackPlace( n.cls, l, s % NXY ), s % NXY, false );
            int m = l == NL ? viaMap( c ) : trackMap( c, l );
            for( Cell q : out ) atomic_ref( word( m, q ) ).fetch_add( TAKEN, memory_order_relaxed );   // others may lay theirs meanwhile
            n.marks.push_back( { m, move( out ) } );
        }
    }
}
void unmark( Net& n )
{
    for( auto& [m, cells] : n.marks ) for( Cell q : cells ) atomic_ref( word( m, q ) ).fetch_sub( TAKEN, memory_order_relaxed );
    n.marks.clear();
}
int conflicts( const Net& n, bool raise, int own = 0 )   // own: 1 while its own marks are on
{
    int k = 0;
    auto over = [&]( int L, Cell q )   // on a layer, or NL: a via there
    {
        if( taken( trackMap( n.cls, L ), q ) <= (uint32_t) own ) return;
        k++; if( raise ) for( int c = 0; c < C; c++ ) if( used[c] ) if( uint32_t& w = word( trackMap( c, L ), q ); w < -RAISED ) w += RAISED;
    };
    for( auto& p : n.paths )
        for( size_t i = 0; i < p.states.size(); i++ )
        {
            int L = p.states[i] / NXY; Cell q = p.states[i] % NXY;
            bool via = i && p.states[i - 1] / NXY != (Cell) L;
            if( via ) over( NL, q );
            if( layerRoutable[L] ) over( L, q );
        }
    return k;
}

// Each thread has its own
template <class T> struct Large : allocator<T>   // large pages: a search goes all over it
{
    template <class U> struct rebind { typedef Large<U> other; };
    T* allocate( size_t n )
    {
        const size_t page = 1 << 21, all = ( n * sizeof( T ) + page - 1 ) / page * page; void* p = aligned_alloc( page, all ); if( !p ) throw bad_alloc();
        madvise( p, all, MADV_HUGEPAGE ); return (T*) p;
    }
    void deallocate( T* p, size_t ) { free( p ); }
};
// A state of the search `id`, if it is that of it: from: the direction it was come to, 8 + the layer for a via, or START
struct Node { float g = 0; uint32_t from : 7 = 0, done : 1 = 0, id : 24 = 0; }; const uint32_t START = 127, SEARCHES = 1 << 24;
struct Spot { uint32_t near = 0, drilled = 0; };   // of a cell: route() whose own vias are too near, search that looked at a via there
thread_local vector<Node, Large<Node>> N; thread_local vector<Spot, Large<Spot>> spots; thread_local uint32_t searchId = 0, routeId = 0;
thread_local vector<uint16_t> goals;   // by block, a bit for each cell
thread_local vector<uint8_t> guideMap;
// What is to be looked at next, by cost, in steps of 0.02 mm; within a step the last first
struct Queue
{
    struct Entry { Cell c; uint32_t next; }; vector<uint32_t> first; vector<Entry> all; size_t at = 0, top = 0, n = 0;   // by step the last entry put, 0: none, and of each the one before
    static size_t step( float f ) { return min( (int) ( f * 50 ), 5000000 ); }
    void push( float f, Cell c )
    {
        const size_t k = max( step( f ), at ); if( k >= first.size() ) first.resize( k * 3 / 2 + 1000 );
        all.push_back( { c, first[k] } ); first[k] = all.size() - 1; top = max( top, k ); n++;
    }
    size_t next() { while( !first[at] ) at++; return at; }
    Cell pop() { const Entry e = all[first[next()]]; first[at] = e.next; n--; return e.c; }
    void clear() { for( size_t k = at; k <= top && k < first.size(); k++ ) first[k] = 0; all.assign( 1, {} ); at = top = n = 0; }
};
vector<uint8_t> crowd; int crowdLayer = 0;   // by cell: how near other lines of a bundle are, 0 to 4; empty: no matter
thread_local Queue Q; thread_local vector<Cell> guideCells;
atomic<long> expanded = 0, coarse = 0;

const float NEVER = 1e9;
inline float octile( float dx, float dy ) { dx = abs( dx ); dy = abs( dy ); return max( dx, dy ) + 0.41421f * min( dx, dy ); }
// What a route() pays
struct Prices
{
    const Net& n; bool hard, guided, special; float guide, hist, pres; vector<float> base; vector<const int*> own; vector<const uint32_t*> in;   // by layer, a mm, and last a via
    bool may( int l, Cell t ) const { const int o = own[l][flat[t]]; return l < NL ? n.may( o ) : o == n.id; }
    float times( int l, Cell t ) const   // on a layer, if special
    {
        float m = 1; if( !dearAt.empty() ) m += dearness( n.id, l, flat[t] ) / layerCost[l];
        if( guided && !guideMap[t + l * NT] ) m *= guide;
        if( !crowd.empty() && l == crowdLayer ) m *= 1 + 0.1f * crowd[flat[t]];
        return m;
    }
    float at( int l, Cell t ) const   // NEVER: closed
    {
        const uint32_t w = in[l][t]; if( w & FIXED || ( w & OWNED && !may( l, t ) ) ) return NEVER;
        const uint32_t k = takenOf( w ); if( k && hard ) return NEVER;
        const float b = !special ? base[l] : l < NL ? base[l] * times( l, t ) : base[l] + ( dearAt.empty() ? 0 : dearVia( n.id, flat[t] ) );
        return hard ? b : b * ( 1 + w / RAISED * hist ) + k * pres;
    }
};
// How far it still is from a cell to the goals, nearly, with all walls, prices and vias: a search over blocks, from the goals towards the start, that goes on
// only as far as it is asked. It sees a block as open and as cheap as its best cells
struct Outlook
{
    // Valid in route `seen`, search `met`, `done`, `told`. way: to the goals. least: the least price in it; gate: of its cells next to each neighbour
    struct Block { uint32_t seen = 0, met = 0, done = 0, told = 0; float way, least, gate[8]; };
    struct Column { uint32_t seen = 0, drilled = 0; float hole; };   // on all layers: the least price of a via
    vector<Block, Large<Block>> blocks; vector<array<float, 16>, Large<array<float, 16>>> ahead; vector<Column> columns;
    uint32_t id = 0; int x0, y0, x1, y1; Queue q; const Prices* pays;
    const Block& look( Cell b )
    {
        Block& k = blocks[b]; if( k.seen == routeId ) return k;
        k.seen = routeId; const int l = b / BXY; const Cell c = b % BXY * 16; const uint32_t* w = pays->in[l] + c;
        uint32_t any = 0; for( int i = 0; i < 16; i++ ) any |= w[i];
        if( any < OWNED && !pays->special ) { k.least = pays->base[l]; fill( k.gate, k.gate + 8, k.least ); return k; }
        float p[16]; k.least = NEVER; for( int i = 0; i < 16; i++ ) k.least = min( k.least, p[i] = pays->at( l, c + i ) );
        k.gate[0] = min( min( p[3], p[7] ), min( p[11], p[15] ) ); k.gate[2] = min( min( p[12], p[13] ), min( p[14], p[15] ) );
        k.gate[4] = min( min( p[0], p[4] ), min( p[8], p[12] ) ); k.gate[6] = min( min( p[0], p[1] ), min( p[2], p[3] ) );
        k.gate[1] = p[15]; k.gate[3] = p[12]; k.gate[5] = p[0]; k.gate[7] = p[3];
        return k;
    }
    // f( part of a step, mm it costs ) for the neighbours of a block that can be come to
    template <class F> void around( Cell b, F f )
    {
        const Block& a = look( b ); if( a.least >= NEVER ) return;
        const int X = b % BXY % BX, Y = b % BXY / BX;
        for( int d = 0; d < 8; d++ )
        {
            const int x = X + DX[d], y = Y + DY[d]; if( x < 0 || y < 0 || x >= BX || y >= BY ) continue;
            const Cell to = b + DX[d] + DY[d] * BX; const Block& z = look( to ); if( z.least >= NEVER ) continue;
            float g = max( a.gate[d], z.gate[d ^ 4] ) < NEVER ? a.gate[d] + z.gate[d ^ 4] : NEVER;
            if( d & 1 && g > a.least + z.least ) for( int turn : { 1, 7 } )   // past the corner, through one of the two beside it
            {
                const int u = d + turn & 7, v = d - turn & 7; const Block& m = look( b + DX[u] + DY[u] * BX );
                if( max( max( a.gate[u], m.gate[u ^ 4] ), max( m.gate[v], z.gate[v ^ 4] ) ) < NEVER ) g = min( g, ( a.gate[u] + m.gate[u ^ 4] + m.gate[v] + z.gate[v ^ 4] ) / 2 );
            }
            if( g < NEVER ) f( to, d, ( g + a.least + z.least ) / 4 * (float) STEP, x, y );
        }
    }
    float least( Cell b ) const { return least( b % BXY % BX, b % BXY / BX ); }
    float least( int x, int y ) const { return octile( max( { x0 - x - 1, x - x1 - 1, 0 } ), max( { y0 - y - 1, y - y1 - 1, 0 } ) ) * 4 * (float) STEP; }   // from the start
    void put( Cell b, float way, int x, int y )
    {
        Block& k = blocks[b]; if( k.met == id && ( k.done == id || k.way <= way ) ) return;
        k.met = id; k.way = way; q.push( way + least( x, y ), b );
    }
    void seed( Cell s ) { put( s / 16, look( s / 16 ).least < NEVER && layerRoutable[s / NT] ? octile( s % 4 - 1.5f, s / 4 % 4 - 1.5f ) * (float) STEP * blocks[s / 16].least : 0, s % NT / 16 % BX, s % NT / 16 / BX ); }   // begins at a cell
    // For a search from a box of blocks; its goals are put next
    void aim( int a, int b, int c, int d ) { if( blocks.empty() ) { blocks.resize( (size_t) BXY * NL ); ahead.resize( (size_t) BXY * NL ); columns.resize( BXY ); } id++; q.clear(); x0 = a; y0 = b; x1 = c; y1 = d; }
    Cell go()   // on by one block, or UINT32_MAX
    {
        const Cell b = q.pop(); Block& k = blocks[b]; if( k.done == id ) return UINT32_MAX;
        k.done = id; coarse++; const int l = b / BXY; const float way = k.way;
        if( layerRoutable[l] ) around( b, [&]( Cell to, int d, float mm, int x, int y ) { put( to, way + mm * ( d & 1 ? 4 * 1.41421f : 4 ), x, y ); } );
        Column& c = columns[b % BXY]; if( c.drilled == id ) return b;
        c.drilled = id;
        if( c.seen != routeId )
        {
            c.seen = routeId; c.hole = NEVER; const Cell t = b % BXY * 16; const uint32_t* w = pays->in[NL] + t; uint32_t any = 0; for( int i = 0; i < 16; i++ ) any |= w[i];
            if( any < OWNED && !pays->special ) c.hole = pays->base[NL]; else for( int i = 0; i < 16; i++ ) c.hole = min( c.hole, pays->at( NL, t + i ) );
        }
        if( c.hole < NEVER ) for( int L = 0; L < NL; L++ ) if( L != l ) put( b % BXY + L * BXY, way + c.hole, b % BXY % BX, b % BXY / BX );
        return b;
    }
    // From a state; NEVER: none can be reached. What costs more than `until`, in steps of the queue from start to goal, is left at a guess, which isn't too much
    float at( Cell s, size_t until )
    {
        const Cell b = s / 16; Block& k = blocks[b]; auto& t = ahead[b]; if( k.told == id ) return t[s % 16];
        while( k.met != id || k.done != id )
        {
            if( !q.n ) return NEVER;
            if( const size_t f = q.next(); f > until ) return max( 0.f, f / 50.f - least( b ) );
            go();
        }
        // From the middle of this block and of those around, the least
        k.told = id; const bool flat = layerRoutable[b / BXY] && look( b ).least < NEVER; const float mm = flat ? k.least * (float) STEP : 0;
        auto from = [&]( float x, float y, float way, float mm ) { for( int i = 0; i < 16; i++ ) t[i] = min( t[i], way + octile( i % 4 - x, i / 4 - y ) * mm ); };
        t.fill( NEVER ); from( 1.5, 1.5, k.way, mm );
        if( flat ) around( b, [&]( Cell to, int d, float mm, int, int ) { if( blocks[to].met == id ) from( 1.5f + DX[d] * 4, 1.5f + DY[d] * 4, blocks[to].way, mm ); } );
        for( uint32_t g = goals[b]; g; g &= g - 1 ) for( int c = countr_zero( g ), i = 0; i < 16; i++ ) t[i] = min( t[i], octile( i % 4 - c % 4, i / 4 - c / 4 ) * mm );
        return t[s % 16];
    }
};
thread_local Outlook outlook;

// Fills the zones of a net around what the others have: pieces of it within a block each, and which group they and the terms are in
struct Fill
{
    struct Bit { Cell block; /* + layer * BXY */ uint32_t cells; }; vector<Bit> bits; int home = -1; /* the largest that hangs together */
    int starved = 0; /* pads with too few spokes on any one piece */ vector<int> up; /* the terms, then the bits */
    int find( int k ) { while( up[k] != k ) k = up[k] = up[up[k]]; return k; }
    void join( int a, int b ) { a = find( a ); b = find( b ); up[max( a, b )] = min( a, b ); }
};
thread_local vector<int> label;   // of states, -1: none
Fill fill( const Net& n )
{
    Fill f; const int T = n.terms.size(); int most = 0; static thread_local vector<int> firstOf; firstOf.resize( BXY, -1 );
    map<int, int> known; for( int k = 0; k < T; k++ ) f.up.push_back( known.insert( { n.terms[k].cluster, k } ).first->second );
    for( size_t z = 0; z < n.pours.size(); z++ )
    {
        const Pour& p = n.pours[z]; const int m = trackMap( p.cls, p.layer ), began = f.bits.size();
        auto bitAt = [&]( Cell t ) { int k = firstOf[t / 16]; if( k >= 0 ) for( ; k < (int) f.bits.size() && f.bits[k].block == t / 16 + p.layer * BXY; k++ ) if( f.bits[k].cells >> t % 16 & 1 ) return k; return -1; };
        for( auto [b, cells] : p.blocks )
        {
            const uint32_t* w = &field[m][b * 16]; uint32_t any = 0, open = cells; for( int i = 0; i < 16; i++ ) any |= w[i];
            if( any % RAISED >= OWNED ) for( int i = 0; i < 16; i++ ) if( const uint32_t v = w[i] % RAISED; v >= OWNED && ( v >= FIXED || owner[m][flat[b * 16 + i]] != n.id ) ) open &= ~( 1 << i );
            if( open ) firstOf[b] = f.bits.size();
            while( open )
            {
                uint32_t one = open & -open; for( uint32_t was = 0; was != one; ) { was = one; one |= ( one << 1 & 0xeeee | one >> 1 & 0x7777 | one << 4 | one >> 4 ) & open; }
                const int k = f.bits.size(); open &= ~one; f.bits.push_back( { b + p.layer * BXY, one } ); f.up.push_back( T + k );
                for( uint32_t edge = one & 0x1111; edge && b % BX; edge &= edge - 1 ) if( const int o = bitAt( b * 16 - 16 + countr_zero( edge ) + 3 ); o >= 0 ) f.join( T + k, T + o );
                for( uint32_t edge = one & 0x000f; edge && b >= (Cell) BX; edge &= edge - 1 ) if( const int o = bitAt( ( b - BX ) * 16 + countr_zero( edge ) + 12 ); o >= 0 ) f.join( T + k, T + o );
            }
        }
        const int end = f.bits.size(); vector<int> piece( end - began ), size( end - began, 0 );
        for( int k = began; k < end; k++ ) { piece[k - began] = f.find( T + k ) - T; if( int& s = size[piece[k - began] - began] += popcount( f.bits[k].cells ); s > most ) { most = s; f.home = T + piece[k - began]; } }
        for( int k = 0; k < T; k++ ) if( n.terms[k].spokes >= 0 && n.terms[k].layers >> p.layer & 1 )
        {
            map<int, int> hits; int most = 0; for( Cell t : n.terms[k].ends[z] ) if( const int b = bitAt( t ); b >= 0 ) most = max( most, ++hits[piece[b - began]] );
            f.starved += most && most < n.terms[k].spokes;
            for( auto [b, c] : hits ) if( c >= n.terms[k].spokes ) f.join( k, T + b );
        }
        for( auto& [b, cells] : p.blocks ) firstOf[b] = -1;
    }
    if( f.home >= 0 ) f.home = f.find( f.home );
    return f;
}

// Lays all of a net. hard: others are walls. Returns what stays open. After stopAt a net without zones keeps what it had
int route( Net& n, double pres, bool hard, bool keep = false )
{
    if( n.pours.empty() && now() > stopAt )
    {
        if( n.clusters > 1 && n.paths.empty() && !n.open ) { n.open = n.clusters - 1; n.late = true; }
        return n.open;
    }
    if( N.empty() ) { const size_t all = (size_t) NT * NL; N.resize( all ); goals.resize( all / 16 ); label.assign( all, -1 ); guideMap.assign( all, 0 ); spots.resize( NT ); }
    n.touched = true;
    vector<Path> before; before.swap( n.paths ); const int openBefore = n.open; const bool lateBefore = n.late; n.open = 0; n.late = false; n.stuck.clear();
    const vector<Path> old = n.pours.empty() && stopAt < 1e30 ? before : vector<Path>();
    if( n.clusters < 2 && n.pours.empty() ) return 0;
    const int c = n.cls; const Class& cl = classes[c];
    double viaCost = P["via"] * n.hop / ( anew ? P["neat"] : 1 ), bend = P["bend"], against = P["against"];
    // States are those of blocks here: a cell in `field`, + layer * NT
    auto toBlocks = [&]( Cell s ) { return tiled[s % NXY] + s / NXY * NT; }; auto toCell = [&]( Cell s ) { return flat[s % NT] + s / NT * NXY; };
    Prices pays{ n, hard, !n.guides.empty(), !n.guides.empty() || !dearAt.empty() || !crowd.empty(), (float) P["guide"], (float) P["hist"], float( pres * 10 ) };
    for( int l = 0; l <= NL; l++ ) { pays.base.push_back( l < NL ? layerCost[l] : viaCost ); pays.own.push_back( owner[trackMap( c, l )].data() ); pays.in.push_back( field[trackMap( c, l )].data() ); }
    const vector<const uint32_t*> in = pays.in; const float* tolls = !tolled || toll[c].empty() ? nullptr : toll[c].data(); const float hist = pays.hist;
    const bool choosy = n.first <= n.last; if( ++routeId == 0 ) routeId = 1;
    struct Clear { bool all; ~Clear() { if( all ) fill( goals.begin(), goals.end(), 0 ); } } clear{ !n.pours.empty() };   // others clear their few
    auto isGoal = [&]( Cell s ) { return goals[s / 16] >> s % 16 & 1; };
    auto setGoal = [&]( Cell s ) { goals[s / 16] |= 1 << s % 16; };
    if( pays.guided )
    {
        for( Cell q : guideCells ) guideMap[q] = 0;
        guideCells.clear();
        for( auto& g : n.guides )
            for( size_t i = 0; i + 1 < max<size_t>( g.line.size(), 2 ); i++ )
            {
                Poly s = { g.line[i], g.line[min( i + 1, g.line.size() - 1 )] };
                cellsNear( s, g.w, [&]( Cell q ) { for( int l = 0; l < NL; l++ ) if( g.layer < 0 || g.layer == l )
                    { guideCells.push_back( tiled[q] + l * NT ); guideMap[guideCells.back()] = 1; } } );
            }
    }

    // With zones, the largest piece of their fills is where all others go, each by itself: so its many cells are marked once only
    int home = -1; map<int, vector<Cell>> members;
    if( !n.pours.empty() )
    {
        Fill f = fill( n ); const int T = n.terms.size(); home = f.home;
        for( int k = 0; k < T; k++ ) { auto& v = members[f.find( k )]; for( Cell s : n.terms[k].cells ) v.push_back( toBlocks( s ) ); }
        for( size_t k = 0; k < f.bits.size(); k++ ) if( const int g = f.find( T + k ); g == home || members.count( g ) )
        {
            // A fill is thinner than a track: one begins only where it fits
            auto [b, cells] = f.bits[k]; if( const int l = b / BXY; layerRoutable[l] )
                for( uint32_t c = cells; c; c &= c - 1 ) if( const Cell t = b % BXY * 16 + countr_zero( c ); in[l][t] & OWNED && pays.own[l][flat[t]] != n.id ) cells &= ~( c & -c );
            if( g == home ) { goals[b] |= cells; if( cells && members[home].empty() ) members[home].push_back( b * 16 + countr_zero( cells ) ); }
            else for( ; cells; cells &= cells - 1 ) members[g].push_back( b * 16 + countr_zero( cells ) );
        }
    }
    else
    {
        // In the rounds what it had stays where nobody else is, if it leads from one thing to another
        if( keep )
        {
            auto far = [&]( Cell s ) { return label[toBlocks( s )] < 1; };
            for( auto& p : before ) { Net one; one.cls = n.cls; one.paths = { p }; if( !conflicts( one, false ) ) n.paths.push_back( move( p ) ); }
            for( auto& p : n.paths ) for( Cell s : p.states ) label[toBlocks( s )]++;
            for( auto& t : n.terms ) for( Cell s : t.cells ) label[toBlocks( s )] += 2;
            while( erase_if( n.paths, [&]( const Path& p ) { if( !far( p.states[0] ) && !far( p.states.back() ) ) return false; for( Cell s : p.states ) label[toBlocks( s )]--; return true; } ) );
            for( auto& p : n.paths ) for( Cell s : p.states ) label[toBlocks( s )] = -1;
            for( auto& t : n.terms ) for( Cell s : t.cells ) label[toBlocks( s )] = -1;
        }
        map<int, int> up; function<int( int )> top = [&]( int k ) { return up[k] == k ? k : up[k] = top( up[k] ); };
        auto put = [&]( Cell c, int k ) { const Cell s = toBlocks( c ); if( label[s] < 0 ) label[s] = k; else up[top( k )] = top( label[s] ); };
        const int P0 = 1 << 24;   // the paths, after all clusters
        for( auto& t : n.terms ) { up.insert( { t.cluster, t.cluster } ); for( Cell s : t.cells ) put( s, t.cluster ); }
        for( size_t k = 0; k < n.paths.size(); k++ ) { up[P0 + k] = P0 + k; for( Cell s : n.paths[k].states ) put( s, P0 + k ); }
        for( auto& t : n.terms ) { auto& v = members[top( t.cluster )]; for( Cell s : t.cells ) { v.push_back( toBlocks( s ) ); label[v.back()] = -1; } }
        for( size_t k = 0; k < n.paths.size(); k++ ) { auto& v = members[top( P0 + k )]; for( Cell s : n.paths[k].states ) { label[toBlocks( s )] = -1; if( layerRoutable[s / NXY] ) v.push_back( toBlocks( s ) ); } }
    }
    n.open += erase_if( members, [&]( auto& m ) { return m.second.empty(); } );   // pads without access
    if( members.size() < 2 ) return 0;
    set<int> cs; map<int, size_t> size; for( auto& [k, v] : members ) { cs.insert( k ); size[k] = v.size(); }
    // Start from the cluster with the fewest places
    int first = members.begin()->first; for( auto& [k, s] : size ) if( s < size[first] ) first = k;
    // Holes of the net's own vias keep their distance too; the very same place is fine
    const double selfHole = cl.drill + H2H;
    auto ownVia = [&]( Cell v )   // of the board
    {
        int x = v % NX, y = v / NX;
        for( auto [dx, dy] : disc( selfHole, 0 ).d ) if( ( dx || dy ) && x + dx >= 0 && y + dy >= 0 && x + dx < NX && y + dy < NY ) spots[tiled[v + dx + dy * NX]].near = routeId;
    };

    for( auto& p : n.paths ) for( size_t i = 1; i < p.states.size(); i++ ) if( p.states[i] / NXY != p.states[i - 1] / NXY ) ownVia( p.states[i] % NXY );
    if( home >= 0 )
    {
        cs.erase( home );
        for( Cell s : members[home] ) setGoal( s );
        // Of what it had, most is still good: such nets have hundreds of short ends
        for( int k : cs ) for( Cell s : members[k] ) label[s] = k;
        for( auto& p : before )
        {
            const int k = label[toBlocks( p.states.back() )]; if( !isGoal( toBlocks( p.states[0] ) ) || !cs.count( k ) ) continue;
            Net one; one.cls = n.cls; one.paths = { p }; if( conflicts( one, false ) ) continue;
            if( bool pays = false; anew && tolls ) { for( size_t i = 1; i < p.states.size(); i++ ) pays |= p.states[i] / NXY != p.states[i - 1] / NXY && tolls[p.states[i] % NXY] > 0; if( pays ) continue; }
            for( Cell s : p.states ) if( layerRoutable[s / NXY] ) setGoal( toBlocks( s ) );
            for( Cell s : members[k] ) setGoal( s );
            for( size_t i = 1; i < p.states.size(); i++ ) if( p.states[i] / NXY != p.states[i - 1] / NXY ) ownVia( p.states[i] % NXY );
            cs.erase( k ); n.paths.push_back( move( p ) );
        }
        for( auto& [k, v] : members ) for( Cell s : v ) label[s] = -1;
        if( cs.empty() ) return 0;
        first = *cs.begin(); for( int k : cs ) if( size[k] < size[first] ) first = k;
    }
    vector<Cell> tree; cs.erase( first ); if( home >= 0 ) cs.insert( home );
    auto grow = [&]( int k ) { tree.insert( tree.end(), members[k].begin(), members[k].end() ); };
    grow( first );

    // By the direction it came: those that it may go on to, no sharper than 90 degrees; what a turn costs
    uint32_t ahead[8] = {}; double turns[8] = {}; for( int a = 0; a < 8; a++ ) for( int d = 0; d < 8; d++ ) if( const int k = min( abs( a - d ), 8 - abs( a - d ) ); k < 3 ) { ahead[a] |= 1 << d; turns[a - d & 7] = k * k * bend; }
    float step[32][8];   // by layer and direction
    for( int l = 0; l < NL; l++ ) for( int d = 0; d < 8; d++ ) step[l][d] = ( d & 1 ? 1.41421 : 1 ) * STEP * layerCost[l] * ( layerPref[l] == 'h' && d % 4 == 2 || layerPref[l] == 'v' && d % 4 == 0 ? against : 1 );
    const float greed = hard ? 1 : P["greed"];
    while( !cs.empty() )
    {
        if( ++searchId == SEARCHES ) { fill( N.begin(), N.end(), Node() ); fill( spots.begin(), spots.end(), Spot() ); searchId = 1; }
        const uint32_t id = searchId; Q.clear(); outlook.pays = &pays;
        // Not where another's new track or via is too near: a pad or a fill can be there all the same, being thinner than a track
        vector<Cell> starts; int x0 = BX, y0 = BY, x1 = 0, y1 = 0;
        for( Cell s : tree ) if( N[s].id != id && !( hard && !isGoal( s ) && layerRoutable[s / NT] && takenOf( in[s / NT][s % NT] ) ) )
        {
            N[s] = { 0, START, 0, id }; starts.push_back( s ); const int b = s % NT / 16, x = b % BX, y = b / BX; x0 = min( x0, x ); y0 = min( y0, y ); x1 = max( x1, x ); y1 = max( y1, y );
        }
        if( home < 0 ) { for( int k : cs ) for( Cell s : members[k] ) setGoal( s ); outlook.aim( x0, y0, x1, y1 ); for( int k : cs ) for( Cell s : members[k] ) outlook.seed( s ); }
        else
        {
            // Goals are nearly everywhere: those that count are the nearest, as seen from here
            outlook.aim( 0, 0, BX, BY ); for( Cell s : starts ) outlook.seed( s );
            vector<Cell> near; size_t last = SIZE_MAX;
            while( outlook.q.n && outlook.q.next() <= last ) if( const Cell b = outlook.go(); b != UINT32_MAX && goals[b] ) { near.push_back( b ); if( last == SIZE_MAX ) last = outlook.q.at + 50; }
            outlook.aim( x0, y0, x1, y1 ); for( Cell b : near ) for( uint32_t g = goals[b]; g; g &= g - 1 ) outlook.seed( b * 16 + countr_zero( g ) );
        }
        for( Cell s : starts ) Q.push( 0, s );
        // A search that takes long is often for a place that is shut in, and would go over the whole board to find that out. Looked at from
        // there it is quickly seen. Whether none of the goals can be come to, as far as `most` cells round each tell; turns aside
        auto shutIn = [&]( size_t most )
        {
            vector<Cell> back; bool shut = true;
            auto add = [&]( Cell t ) { if( N[t].id == id ) shut = false; else if( label[t] == -1 ) { label[t] = -3; back.push_back( t ); } };
            for( int k : cs ) if( shut )
            {
                const size_t before = back.size(); for( Cell s : members[k] ) add( s );
                for( size_t i = before; i < back.size() && shut; i++ )
                {
                    const Cell s = back[i], p = s % NT; const int l = s / NT; if( back.size() - before > most ) shut = false;
                    if( layerRoutable[l] && pays.at( l, p ) < NEVER ) for( int d = 0; d < 8; d++ ) if( !( in[l][p] >> d & 1 ) ) add( s + hop[s % 16][d] );
                    if( pays.at( NL, p ) < NEVER && spots[p].near != routeId ) for( int L = 0; L < NL; L++ )
                        if( L != l && ( layerRoutable[L] || N[p + L * NT].id == id ) ) add( p + L * NT );
                }
            }
            for( Cell t : back ) label[t] = -1;
            return shut;
        };
        Cell end = UINT32_MAX; long count = 0, look = 1 << 17;
        while( Q.n )
        {
            if( !( count & 0xfff ) && now() > stopAt ) { n.late = true; break; }
            if( home < 0 && count == look ) { if( shutIn( look / 8 ) ) break; look *= 2; }
            const Cell s = Q.pop(); if( N[s].done ) continue;
            const float g = N[s].g;
            if( isGoal( s ) ) { end = s; break; }
            const float left = outlook.at( s, Q.at + 25 ); if( left >= NEVER ) continue;
            if( const float f = g + left * greed; Queue::step( f ) > Q.at ) { Q.push( f, s ); continue; }   // it was a guess
            N[s].done = 1; count++;
            const int l = s / NT, came = N[s].from; const Cell p = s % NT;
            auto reach = [&]( Cell t, float g, uint32_t from )
            {
                Node& to = N[t]; if( to.id == id && ( to.done || g >= to.g - 1e-6f ) ) return;
                if( const float left = isGoal( t ) ? 0 : outlook.at( t, 0 ); left < NEVER ) { to = { g, from, 0, id }; Q.push( g + left * greed, t ); }
            };
            if( layerRoutable[l] ) for( uint32_t ways = ~in[l][p] & ( came < 8 ? ahead[came] : 255 ); ways; ways &= ways - 1 )
            {
                const int d = countr_zero( ways ); const Cell t = s + hop[s % 16][d], w = t - l * NT; const uint32_t to = in[l][w];
                if( to & FIXED || ( to & OWNED && !pays.may( l, w ) ) || ( choosy && n.passes( pays.own[l][flat[p]], pays.own[l][flat[w]] ) ) ) continue;
                const uint32_t k = takenOf( to ); if( k && hard ) continue;
                float cost = step[l][d]; if( pays.special ) cost *= pays.times( l, w );
                if( !hard ) cost = cost * ( 1 + to / RAISED * hist ) + ( d & 1 ? 1.41421f : 1 ) * (float) STEP * k * pays.pres;
                reach( t, g + cost + ( came < 8 ? turns[came - d & 7] : 0 ), d );
            }
            // The first to come to a cell is the best to go on from to the other layers
            Spot& spot = spots[p]; if( spot.drilled == id || spot.near == routeId ) continue;
            spot.drilled = id; float cost = pays.at( NL, p ); if( cost >= NEVER ) continue;
            if( tolls ) cost += tolls[flat[p]];
            // A track may be wider than the via that it begins at: then it does not fit wherever that does
            for( int L = 0; L < NL; L++ ) if( const Cell t = p + L * NT; L != l && ( isGoal( t ) || ( layerRoutable[L] && pays.at( L, p ) < NEVER ) ) ) reach( t, g + cost, 8 + l );
        }
        expanded += count;
        if( home >= 0 ) cs.erase( home ); else for( int k : cs ) for( Cell s : members[k] ) goals[s / 16] = 0;
        if( end == UINT32_MAX ) { n.open++; if( !n.late ) n.stuck.push_back( toCell( tree[0] ) ); }
        else
        {
            Path path;
            for( Cell s = end; ; )
            {
                path.states.push_back( toCell( s ) ); const int from = N[s].from; if( from == START ) break;
                if( from >= 8 ) { ownVia( flat[s % NT] ); s = s % NT + ( from - 8 ) * NT; } else s += hop[s % 16][from ^ 4];
            }
            if( home < 0 )   // the cluster that it came to joins the tree
            {
                int hit = -1; for( int k : cs ) if( hit < 0 && find( members[k].begin(), members[k].end(), end ) != members[k].end() ) hit = k;
                grow( hit ); cs.erase( hit );
            }
            else for( Cell s : tree ) setGoal( s );
            for( Cell s : path.states ) if( layerRoutable[s / NXY] ) { if( home < 0 ) tree.push_back( toBlocks( s ) ); else setGoal( toBlocks( s ) ); }
            n.paths.push_back( move( path ) );
            if( home < 0 ) continue;
        }
        // This start can't be left, or none of the others reached, or it is home: on with the next one
        if( cs.empty() ) break;
        first = *cs.begin(); cs.erase( first ); tree.clear(); grow( first ); if( home >= 0 ) cs.insert( home );
    }
    if( n.late && !old.empty() ) { n.paths = old; n.open = openBefore; n.late = lateBefore; }
    return n.open;
}

// Lays these anew, several at once: they don't see each other, what clashes is sorted out in the next round. all: also those that are in nobody's way
// by the time it is their turn. each: so many nets for each that is laid at the same time
void layAll( const vector<int>& which, double pres, bool hard, bool all, double each )
{
    #pragma omp parallel for schedule( dynamic, 1 ) num_threads( clamp( (int) ( which.size() / each ), 1, omp_get_max_threads() ) )
    for( int i : which )
    {
        Net& n = nets[i]; if( !all && !n.open && !conflicts( n, false, 1 ) ) continue;
        unmark( n ); route( n, pres, hard, true ); mark( n );
    }
}

// Lines side by side from one row of pads to another, in this order, on layer l and without a via. The shortest way of one line can take the gap that
// the pad beside it needs; no other line's way cures that. So the side comes first: each line goes as close along the one before it as the
// rules allow (depth first, always the turn nearest to it), and none behind a pad that is still to come. Then each is laid as short as it goes
// with all the others there, until that gains nothing. From either end of the row and along either side; the best has the most lines, then the least length.
// The first line has none to go along: it keeps to a wall from its pads away from the row, or (`bare`), where that
// would bar the way, to what lies beside its pad.
double lengthOf( int& vias );
struct Lane { int net; pair<double, double> a, b; };
vector<pair<int, Path>> sideBySide( const vector<vector<Lane>>& ways, int l, double gap )
{
    vector<pair<int, Path>> best; double bestLength = 1e30;
    auto cell = [&]( pair<double, double> p ) { return pair<int, int>{ (int) lround( ( p.first - X0 ) / STEP ), (int) lround( ( p.second - Y0 ) / STEP ) }; };
    vector<uint32_t> wall( NXY, 0 ), been( NXY, 0 ); uint32_t id = 0;
    for( double room : { 4.0, 12.0 } ) for( auto& lanes : ways )   // room: mm around both rows
    {
        if( best.size() == ways[0].size() ) break;
        double x1 = 1e9, y1 = 1e9, x2 = -1e9, y2 = -1e9;
        for( auto& k : lanes ) for( auto [x, y] : { k.a, k.b } ) { x1 = min( x1, x ); y1 = min( y1, y ); x2 = max( x2, x ); y2 = max( y2, y ); }
        const auto [left, top] = cell( { x1 - room, y1 - room } ); const auto [right, bottom] = cell( { x2 + room, y2 + room } );
        auto in = [&]( int x, int y ) { return x >= max( 0, left ) && y >= max( 0, top ) && x <= min( NX - 1, right ) && y <= min( NY - 1, bottom ); };
        // f( x, y ) for the cells from one to the other; tight: without a gap at the corners
        auto along = [&]( pair<int, int> a, pair<int, int> b, bool tight, auto f )
        {
            const int n = max( { abs( b.first - a.first ), abs( b.second - a.second ), 1 } ); int x = a.first, y = a.second; f( x, y );
            for( int i = 1; i <= n; i++ )
            {
                const int u = a.first + lround( double( b.first - a.first ) * i / n ), v = a.second + lround( double( b.second - a.second ) * i / n );
                if( tight && u != x && v != y ) f( u, y );
                f( x = u, y = v );
            }
        };
        for( int variant = 0; variant < 16; variant++ )
        {
            if( variant % 4 == 0 && best.size() == ways[0].size() ) break;   // all there: four ways of them were compared
            vector<Lane> row = lanes; if( variant & 1 ) reverse( row.begin(), row.end() );
            const int turn = variant & 2 ? -1 : 1; const bool bare = variant & 4, loose = variant & 8; vector<int> laid; const Lane* last = nullptr;
            for( size_t k = 0; k < row.size(); k++ )
            {
                Net& n = nets[row[k].net]; const int m = trackMap( n.cls, l ); const auto a = cell( row[k].a ), b = cell( row[k].b );
                if( !in( a.first, a.second ) || !in( b.first, b.second ) ) continue;
                const Cell from = a.first + a.second * NX, to = b.first + b.second * NX; id++;
                auto fence = [&]( pair<int, int> p, pair<int, int> q ) { along( p, q, true, [&]( int x, int y ) { if( in( x, y ) ) wall[x + y * NX] = id; } ); };
                auto beyond = [&]( size_t i, size_t from, pair<double, double> Lane::*end )   // from this pad away from the other, to the edge
                {
                    auto p = cell( row[i].*end ); const auto q = cell( row[from].*end ); int dx = p.first - q.first, dy = p.second - q.second; if( !dx && !dy ) dy = -1;
                    while( in( p.first, p.second ) ) { p.first += dx; p.second += dy; }
                    return p;
                };
                pair<int, int> lean = a;   // where what it goes along begins, as seen from its pad
                for( auto end : { &Lane::a, &Lane::b } )
                {
                    const auto here = cell( row[k].*end ); pair<int, int> there;
                    if( last ) there = cell( last->*end );
                    else there = beyond( k, min( k + 1, row.size() - 1 ), end );
                    if( last || !bare ) fence( here, there );
                    if( end == &Lane::a ) lean = there;
                    for( size_t j = k + 1; j + 1 < row.size(); j++ ) fence( cell( row[j].*end ), cell( row[j + 1].*end ) );
                    if( !loose && k + 1 < row.size() ) fence( cell( row.back().*end ), beyond( row.size() - 1, row.size() - 2, end ) );
                }
                wall[from] = wall[to] = 0;
                auto free = [&]( Cell p, int d )   // whether it may go on from there
                {
                    const int x = p % NX + DX[d], y = p / NX + DY[d]; if( !in( x, y ) ) return false;
                    const Cell q = x + y * NX; return wall[q] != id && n.may( owner[m][q] ) && !taken( m, q ) && !( word( m, p ) >> d & 1 );
                };
                auto turnOf = [&]( int back, int i ) { return ( back + turn * i + 16 ) % 8; };   // the ways on, the nearest to the side first
                const int first = lround( atan2( lean.second - a.second, lean.first - a.first ) / ( M_PI / 4 ) );
                vector<pair<Cell, array<int, 2>>> way = { { from, { turnOf( first, 0 ), 0 } } };   // a cell, the turn that comes first there, how many were tried
                been[from] = id;
                while( !way.empty() && way.back().first != to )
                {
                    auto& [p, at] = way.back();
                    if( at[1] == 8 ) { way.pop_back(); continue; }
                    const int d = turnOf( at[0], at[1]++ ); if( !free( p, d ) ) continue;
                    const Cell q = p + DX[d] + DY[d] * NX; if( been[q] == id ) continue;
                    been[q] = id; way.push_back( { q, { turnOf( d + 4, 1 ), 0 } } );
                }
                if( way.empty() ) continue;
                // No curls about its own pads: straight from the middle to where it leaves what is around them for good
                vector<Cell> s; for( auto& w : way ) s.push_back( w.first );
                for( int end = 0; end < 2; end++ )
                {
                    size_t out = 0; for( size_t i = 0; i < s.size() && hypot( cx( s[i] % NX ) - cx( s[0] % NX ), cy( s[i] / NX ) - cy( s[0] / NX ) ) < 1.5; i++ ) if( owner[m][s[i]] == n.id ) out = i;
                    vector<Cell> t; bool ok = true;
                    along( { s[0] % NX, s[0] / NX }, { s[out] % NX, s[out] / NX }, false, [&]( int x, int y ) { t.push_back( x + y * NX ); ok &= n.may( owner[m][t.back()] ) && !taken( m, t.back() ); } );
                    if( ok ) { t.insert( t.end(), s.begin() + out + 1, s.end() ); s = move( t ); }
                    reverse( s.begin(), s.end() );
                }
                // Nor into pockets and out again, if no other line has room in their mouth
                const double mouth = classes[n.cls].wide[l] + clr[TT][n.cls][n.cls] + STEP;
                for( size_t i = 0; i + 2 < s.size(); i++ ) for( size_t j = s.size() - 1; j > i + 2; j-- )
                {
                    const double far = hypot( cx( s[i] % NX ) - cx( s[j] % NX ), cy( s[i] / NX ) - cy( s[j] / NX ) );
                    if( far > mouth ) { j -= min( j - i - 2, (size_t) max( 0.0, ( far - mouth ) / STEP / 1.5 ) ); continue; }
                    if( ( j - i ) * STEP < 2 * far ) break;
                    vector<Cell> t; bool ok = true;
                    along( { s[i] % NX, s[i] / NX }, { s[j] % NX, s[j] / NX }, false, [&]( int x, int y ) { t.push_back( x + y * NX ); ok &= wall[t.back()] != id && n.may( owner[m][t.back()] ) && !taken( m, t.back() ); } );
                    if( !ok ) continue;
                    t.insert( t.begin(), s.begin(), s.begin() + i ); t.insert( t.end(), s.begin() + j + 1, s.end() ); s = move( t ); break;
                }
                Path p; for( Cell q : s ) p.states.push_back( q + l * NXY );
                n.paths = { p }; n.open = 0; mark( n ); laid.push_back( row[k].net ); last = &row[k];
            }
            int vias; double length = 1e30;
            for( int round = 0; round < 20; round++ )
            {
                // Drawn short, the others may leave room for who had none
                if( round ) for( auto& k : row ) if( Net& n = nets[k.net]; n.paths.empty() )
                {
                    route( n, 0, true ); if( n.open || n.paths.empty() ) { n.paths.clear(); n.open = 0; continue; }
                    mark( n ); laid.push_back( k.net ); length = 1e30;
                }
                for( int i : laid )
                {
                    Net& n = nets[i]; auto was = n.paths; unmark( n ); route( n, 0, true );
                    if( n.open || n.paths.empty() ) { n.paths = was; n.open = 0; }
                    mark( n );
                }
                const double now = lengthOf( vias ); if( now > length - 0.1 ) break;
                length = now;
            }
            // Who goes far round the others is better off by itself
            auto mm = [&]( int i ) { double sum = 0; auto& s = nets[i].paths[0].states; for( size_t k = 1; k < s.size(); k++ ) sum += hypot( (int) ( s[k] % NXY % NX ) - (int) ( s[k - 1] % NXY % NX ), (int) ( s[k] % NXY / NX ) - (int) ( s[k - 1] % NXY / NX ) ) * STEP; return sum; };
            for( bool again = true; again; )
            {
                again = false; vector<int> there; for( auto& k : row ) if( !nets[k.net].paths.empty() ) there.push_back( k.net );
                for( size_t k = 0; k < there.size() && there.size() > 2 && !again; k++ )
                    if( const double most = max( k ? mm( there[k - 1] ) : 0, k + 1 < there.size() ? mm( there[k + 1] ) : 0 ); mm( there[k] ) > 1.35 * most )
                        { unmark( nets[there[k]] ); nets[there[k]].paths.clear(); erase( laid, there[k] ); again = true; }
            }
            length = lengthOf( vias );
            if( laid.size() > best.size() || ( laid.size() == best.size() && length < bestLength - 0.1 ) )
            {
                best.clear(); bestLength = length;
                for( int i : laid ) best.push_back( { i, nets[i].paths[0] } );
            }
            if( P["quiet"] == 0 ) cerr << "side by side, " << ( variant & 1 ? "last" : "first" ) << " line first, " << ( turn > 0 ? "one" : "other" ) << " side, " << ( bare ? "no wall, " : "" ) << ( loose ? "round the end, " : "" ) << room << " mm: " << laid.size() << " of " << lanes.size() << ", " << length << " mm, " << now() << " s\n";
            for( int i : laid ) { unmark( nets[i] ); nets[i].paths.clear(); }
        }
    }
    // Then apart, where there is room: near to another line a step costs a little more
    for( auto& [i, p] : best ) { nets[i].paths = { p }; nets[i].open = 0; mark( nets[i] ); }
    crowdLayer = l;
    for( int round = 0; round < 10 && gap > 0; round++ )
    {
        for( auto& [i, p] : best )
        {
            Net& n = nets[i]; crowd.assign( NXY, 0 );
            for( auto& [j, other] : best ) if( j != i )
            {
                const double least = ( classes[n.cls].wide[l] + classes[nets[j].cls].wide[l] ) / 2, far = least + gap; const int r = ceil( far / STEP );
                for( Cell s : nets[j].paths[0].states ) for( int dy = -r; dy <= r; dy++ ) for( int dx = -r; dx <= r; dx++ )
                {
                    const int x = s % NXY % NX + dx, y = s % NXY / NX + dy; const double d = hypot( dx, dy ) * STEP; if( d >= far || x < 0 || y < 0 || x >= NX || y >= NY ) continue;
                    auto& c = crowd[x + y * NX]; c = max( (int) c, min( 4, (int) ceil( ( far - d ) / gap * 4 ) ) );
                }
            }
            unmark( n ); route( n, 0, true ); if( n.open || n.paths.empty() ) { n.paths = { p }; n.open = 0; } p = n.paths[0]; mark( n );
        }
        reverse( best.begin(), best.end() );
    }
    crowd.clear(); for( auto& [i, p] : best ) { unmark( nets[i] ); nets[i].paths.clear(); }
    return best;
}
double lengthOf( int& vias )
{
    double l = 0; vias = 0;
    for( auto& n : nets ) for( auto& p : n.paths ) for( size_t i = 1; i < p.states.size(); i++ )
    {
        Cell a = p.states[i], b = p.states[i - 1];
        if( a / NXY != b / NXY ) vias++;
        else l += ( abs( (int) ( a % NXY % NX ) - (int) ( b % NXY % NX ) ) && abs( (int) ( a % NXY / NX ) - (int) ( b % NXY / NX ) ) ? 1.41421 : 1 ) * STEP;
    }
    return l;
}

int main( int argc, char** argv )
{
    string steer;
    for( int i = 3; i < argc; i++ ) { string a = argv[i]; size_t e = a.find( '=' ); if( a.substr( 0, e ) == "steer" ) { steer = a.substr( e + 1 ); continue; } if( !P.count( a.substr( 0, e ) ) ) { cerr << "unknown " << a << "\n"; return 2; } P[a.substr( 0, e )] = stod( a.substr( e + 1 ) ); }
    if( argc < 3 ) { cerr << "usage: kicad-router SNAPSHOT RESULT [key=value ...]; snapshots of version " << VERSION << "\n"; return 2; }
    // The CPUs that the process may use, not all of the machine: half of them, unless told
    if( !P["threads"] ) P["threads"] = max( 1, omp_get_num_procs() / 2 );
    P["threads"] = clamp( (int) P["threads"], 1, omp_get_num_procs() ); omp_set_num_threads( (int) P["threads"] );
    bool talk = !P["quiet"];
    vector<tuple<int, int, double>> wide; vector<array<int, 3>> places; vector<pair<int, vector<array<int, 3>>>> laid;
    vector<vector<Lane>> bundle; double bundleGap = 0;
    enum { ONLY = -1, TRACK = -2, VIA = -3 }; struct Obs { int net; unsigned mask; char kind; int q; double r; Poly p; int place = 0; }; vector<Obs> obs;
    const double NONE = -1e9; vector<vector<pair<double, double>>> keep;
    vector<pair<double, Poly>> pasted; struct Hole { double x, y, r, k; int net = 0; }; map<int, int> soft;   // net: group
    vector<Hole> holes; double X1 = 0, Y1 = 0;
    ifstream in( argv[1] ); string line;
    if( !getline( in, line ) ) { cerr << "can't read " << argv[1] << "\n"; return 2; }
    if( line != "snapshot " + to_string( VERSION ) ) { cerr << "this router reads snapshots of version " << VERSION << ", and this one begins with \"" << line.substr( 0, 40 ) << "\"\n"; return 2; }
    while( getline( in, line ) )
    {
        istringstream s( line ); string w; s >> w;
        auto poly = [&]() { int k; s >> k; Poly p( k ); for( auto& [x, y] : p ) s >> x >> y; return p; };
        if( w == "grid" ) s >> STEP >> X0 >> Y0 >> X1 >> Y1;
        else if( w == "layer" ) { string nm; int r; double c; char d; s >> nm >> r >> c >> d; layerName.push_back( nm ); layerRoutable.push_back( r ); layerCost.push_back( c ); layerPref.push_back( d ); }
        else if( w == "class" ) { int id; Class c; s >> id >> c.w >> c.via >> c.drill; c.wide.assign( layerName.size(), c.w ); classes.push_back( c ); for( auto& k : clr ) { k.resize( classes.size() ); for( auto& r : k ) r.resize( classes.size(), 0.2 ); } }
        else if( w == "width" ) { int c, l; s >> c >> l; s >> classes[c].wide[l]; }
        else if( w == "clr" ) { int a, b; double tt, tv, vt, vv; s >> a >> b >> tt >> tv >> vt >> vv; clr[TT][a][b] = clr[TT][b][a] = tt; clr[TV][a][b] = clr[VT][b][a] = tv; clr[VT][a][b] = clr[TV][b][a] = vt; clr[VV][a][b] = clr[VV][b][a] = vv; }
        else if( w == "keep" ) { size_t q, c; double t, v; s >> q >> c >> t >> v; if( q >= keep.size() ) keep.resize( q + 1 ); if( c >= keep[q].size() ) keep[q].resize( c + 1, { NONE, NONE } ); keep[q][c] = { t, v }; }
        else if( w == "apart" ) { int a, b; double v; s >> a >> b >> v; wide.push_back( { a, b, v } ); }
        else if( w == "laid" ) { int id, k; s >> id >> k; vector<array<int, 3>> c( k ); for( auto& [x, y, l] : c ) s >> x >> y >> l; if( netIndex.count( id ) ) laid.push_back( { netIndex[id], c } ); }
        else if( w == "region" ) { size_t id; Region r; s >> id >> r.mask >> r.reach; if( id >= regions.size() ) regions.resize( id + 1 ); regions[id].mask = r.mask; regions[id].reach = r.reach; regions[id].parts.push_back( poly() ); }
        else if( w == "in" ) { int c, p, k; s >> c >> p >> k; places.push_back( { c, p, k } ); }
        else if( w == "neck" ) { int a, b; s >> a >> b; classes[a].neck = b; }
        else if( w == "h2h" ) s >> H2H;
        else if( w == "net" ) { Net n; s >> n.id >> n.cls; s >> n.name; netIndex[n.id] = nets.size(); nets.push_back( n ); }
        else if( w == "obs" ) { Obs o; string q; s >> o.net >> o.mask >> o.kind >> q >> o.r; o.q = q == "0" ? ONLY : q == "t" ? TRACK : q == "v" ? VIA : stoi( q ); o.p = poly(); obs.push_back( o ); }
        else if( w == "hole" ) { Hole h; s >> h.x >> h.y >> h.r >> h.k; holes.push_back( h ); }
        else if( w == "paste" ) { double r; s >> r; pasted.push_back( { r, poly() } ); }
        else if( w == "term" ) { int id; Term t; s >> id >> t.cluster >> t.layers >> t.x >> t.y; t.poly = poly(); nets[netIndex.at( id )].terms.push_back( t ); }
        else if( w == "spokes" ) { int id, k; double x, y, g, a; s >> id >> x >> y >> g >> k >> a; for( auto& t : nets[netIndex.at( id )].terms ) if( t.x == x && t.y == y ) { t.gap = g; t.spokes = k; t.angle = a; } }
        else if( w == "pour" ) { int id; Pour p; s >> id >> p.layer >> p.cls >> p.priority; p.outline = poly(); nets[netIndex.at( id )].pours.push_back( p ); }
        else if( w == "soft" ) { int id, g; s >> id >> g; soft[id] = g; }
        else if( w == "bundle" ) { s >> bundleGap; int id; Lane k; vector<Lane> all; while( s >> id >> k.a.first >> k.a.second >> k.b.first >> k.b.second ) { k.net = netIndex.at( id ); all.push_back( k ); } bundle.push_back( all ); }
        else if( w == "swap" ) { int id; s >> id; Net& n = nets[netIndex.at( id )]; s >> n.first >> n.last; }
        else if( w == "dear" ) { Dear d; s >> d.piece >> d.net >> d.layer >> d.cost; d.p = poly(); dear.push_back( d ); }
        else if( w == "guide" ) { int id; Net::Guide g; s >> id >> g.layer >> g.w; g.line = poly(); nets[netIndex.at( id )].guides.push_back( g ); }
        else { cerr << "unknown line in the snapshot: " << line.substr( 0, 80 ) << "\n"; return 2; }
    }
    NX = (int) ( ( X1 - X0 ) / STEP ) + 1; NY = (int) ( ( Y1 - Y0 ) / STEP ) + 1; NXY = NX * NY; NL = layerName.size();
    for( auto& o : obs ) if( o.q >= (int) keep.size() ) keep.resize( o.q + 1 );   // rules that ask nothing of anybody
    for( auto& k : keep ) k.resize( classes.size(), { NONE, NONE } );
    C = classes.size() - places.size(); BORDER = regions.empty() ? 0 : regions.size();
    for( int c = 0; c < (int) classes.size(); c++ ) { Class& a = classes[c]; a.in.assign( BORDER + 1, c ); a.written = a.wide; a.written.push_back( a.via ); a.written.push_back( a.drill ); }
    for( auto [c, p, k] : places ) classes[c].in[p] = k;
    for( int c = 0; c < C; c++ )
    {
        // On a border there is room for the widest
        Class &a = classes[c], &b = classes[a.in[BORDER]];
        for( int k : a.in )
        {
            const Class& x = classes[k]; vector<double> half( NL + 1, x.via / 2 ); for( int l = 0; l < NL; l++ ) half[l] = x.wide[l] / 2;
            if( a.most.empty() ) a.least = a.most = half;
            for( int l = 0; l <= NL; l++ ) { a.least[l] = min( a.least[l], half[l] ); a.most[l] = max( a.most[l], half[l] ); }
            b.drill = max( b.drill, x.drill );
        }
        for( int l = 0; l < NL; l++ ) b.wide[l] = 2 * a.most[l];
        b.via = 2 * a.most[NL];
    }
    if( BORDER )
    {
        double band = 0, far = 0; for( int c = 0; c < C; c++ ) for( double h : classes[c].most ) band = max( band, h );
        for( auto& k : clr ) for( auto& r : k ) for( double x : r ) far = max( far, x );
        band += 1.5 * STEP; far += 3 * band + 0.5;
        map<vector<int>, int> known; vector<vector<int>> which;
        for( int l = 0; l < NL; l++ )
        {
            vector<int> on; for( int r = 1; r < BORDER; r++ ) if( regions[r].mask >> l & 1 ) on.push_back( r );
            auto [f, isNew] = known.insert( { on, (int) which.size() } ); if( isNew ) which.push_back( on );
            groundOf.push_back( f->second );
        }
        for( auto& on : which )
        {
            grounds.push_back( { vector<uint8_t>( NXY, 0 ), vector<uint8_t>( NXY, 0 ), vector<uint16_t>( NXY, FAR ) } ); Ground& g = grounds.back();
            for( int r : on ) for( int y = 0; y < NY; y++ )
            {
                vector<double> cuts; const double v = cy( y );   // holes and all parts at once
                for( auto& p : regions[r].parts ) for( size_t i = 0, j = p.size() - 1; i < p.size(); j = i++ )
                    if( ( p[i].second > v ) != ( p[j].second > v ) ) cuts.push_back( ( p[j].first - p[i].first ) * ( v - p[i].second ) / ( p[j].second - p[i].second ) + p[i].first );
                sort( cuts.begin(), cuts.end() );
                for( size_t i = 0; i + 1 < cuts.size(); i += 2 )
                    for( int x = max( 0, (int) ceil( ( cuts[i] - X0 ) / STEP ) ); x <= min( NX - 1, (int) floor( ( cuts[i + 1] - X0 ) / STEP ) ); x++ ) g.in[x + y * NX] = r;
            }
            for( int r : on ) for( auto& p : regions[r].parts ) for( size_t i = 0; i < p.size(); i++ )
            {
                Poly side = { p[i], p[( i + 1 ) % p.size()] };
                cellsNear( side, far, [&]( Cell q )
                {
                    const double d = dist( side, cx( q % NX ), cy( q / NX ) );
                    g.off[q] = min<double>( g.off[q], min( d * 1e3, FAR - 1.0 ) );
                    if( d < band && g.in[q] != r ) g.near[q] = g.in[q] || ( g.near[q] && g.near[q] != r ) ? BORDER : r;
                } );
            }
        }
    }
    if( BORDER )
    {
        mapPlaces(); grounds.clear();
        for( int c = 0; c < C; c++ ) for( int p = BORDER + 1; p < PLACES; p++ )
        {
            Class both = classes[c]; both.via = both.drill = 0;
            for( int r : combos[p] ) if( r ) { auto& x = classes[classes[c].in[r]]; both.via = max( both.via, x.via ); both.drill = max( both.drill, x.drill ); }
            both.written[NL] = both.via; both.written[NL + 1] = both.drill;
            classes[c].in.push_back( classes.size() ); classes.push_back( both );
        }
    }
    apart = clr; for( auto [a, b, v] : wide ) for( auto& k : apart ) for( int i = 0; i <= BORDER; i++ ) for( int j = 0; j <= BORDER; j++ ) if( int x = classes[a].in[i], y = classes[b].in[j]; true ) k[x][y] = max( v, k[x][y] ), k[y][x] = max( v, k[y][x] );
    // Tracks and vias that are there have a place as well
    for( auto& o : obs ) if( BORDER && ( o.q == TRACK || o.q == VIA ) )
    {
        const int c = o.net && netIndex.count( o.net ) ? nets[netIndex[o.net]].cls : 0; int l = 0; while( l < NL - 1 && !( o.mask >> l & 1 ) ) l++;
        auto [ax, ay] = o.p.front(); auto [bx, by] = o.p.back(); const int n = (int) ceil( hypot( bx - ax, by - ay ) / STEP ) + 1;
        for( int i = 0; i <= n; i++ )
        {
            const int x = clamp( (int) lround( ( ax + ( bx - ax ) * i / n - X0 ) / STEP ), 0, NX - 1 ), y = clamp( (int) lround( ( ay + ( by - ay ) * i / n - Y0 ) / STEP ), 0, NY - 1 );
            const int k = o.q == VIA ? viaPlace( c, x + y * NX ) : trackPlace( c, l, x + y * NX );
            o.place = i && k != o.place ? BORDER : k;
        }
    }
    // How far something of class c in a place stays from it: a track on a layer, or a via (l == NL)
    auto from = [&]( const Obs& o, int c, int l, int there )
    {
        const bool via = l == NL; double most = NONE;
        if( o.q == ONLY ) return 0.0;
        for( int k = via ? 0 : l; k <= ( via ? NL - 1 : l ); k++ ) if( o.mask >> k & 1 )
        {
            const int mine = classes[c].in[onLayer( there, k )];
            if( o.q >= 0 ) most = max( most, via ? keep[o.q][mine].second : keep[o.q][mine].first );
            else most = max( most, apart[( o.q == VIA ) * 2 + via][classes[o.net && netIndex.count( o.net ) ? nets[netIndex[o.net]].cls : c].in[onLayer( o.place, k )]][mine] );
        }
        return most;
    };
    used.assign( C, 0 ); for( auto& n : nets ) if( !n.terms.empty() || !n.pours.empty() ) { used[n.cls] = 1; for( auto& p : n.pours ) used[p.cls] = 1; }
    for( auto& l : laid ) used[nets[l.first].cls] = 1;
    for( int c = 0; c < C; c++ ) if( const int k = classes[c].neck; used[c] && k >= 0 ) used[k] = 1;
    setTiles(); owner.resize( C * ( NL + 1 ) ); field.resize( C * ( NL + 1 ) );
    for( int m = 0; m < C * ( NL + 1 ); m++ ) if( used[m / ( NL + 1 )] ) { owner[m].assign( NXY, 0 ); field[m].assign( NT, OWNED | FIXED ); }
    for( auto& m : field ) if( !m.empty() ) for( int y = 0; y < NY; y++ ) for( int x = 0; x < NX; x++ )
    {
        uint32_t& w = m[tiled[x + y * NX]]; w = 0; if( x && y && x < NX - 1 && y < NY - 1 ) continue;
        for( int d = 0; d < 8; d++ ) if( const int X = x + DX[d], Y = y + DY[d]; X < 0 || Y < 0 || X >= NX || Y >= NY ) w |= 1 << d;
    }
    // A track between two cells comes closer to a corner than the cells are: there it depends on the step
    auto wall = [&]( const Poly& p, double r, int c, int l, int there, int net )
    {
        const int map = trackMap( c, l ); r += P["margin"] / 2;
        cellsNear( p, sqrt( r * r + STEP * STEP / 2 ), [&]( Cell q )
        {
            if( owner[map][q] == -1 || ( owner[map][q] && owner[map][q] == net ) || ( BORDER && there != trackPlace( c, l, q ) ) ) return;
            double x = cx( q % NX ), y = cy( q / NX );
            if( dist( p, x, y ) < r ) { claim( map, q, net ); return; }
            for( int d = 0; d < 8; d++ ) for( double t = 0.125; t < 1; t += 0.125 ) if( dist( p, x + DX[d] * STEP * t, y + DY[d] * STEP * t ) < r )
            {
                int X = q % NX + DX[d], Y = q / NX + DY[d]; word( map, q ) |= 1 << d;
                if( X >= 0 && Y >= 0 && X < NX && Y < NY ) word( map, X + Y * NX ) |= 1 << ( d + 4 ) % 8;   // the far end may be out of reach here
            }
        } );
    };
    auto viaWall = [&]( const Poly& p, double r, int c, int there, int net )
    {
        cellsNear( p, r, [&]( Cell q ) { if( !BORDER || there == viaPlace( c, q ) ) claim( viaMap( c ), q, net ); } );
    };
    auto isSoft = [&]( const Obs& o ) { return ( o.q == TRACK || o.q == VIA ) && soft.count( o.net ); };
    for( auto& o : obs ) if( isSoft( o ) && o.q == VIA ) for( auto& h : holes ) if( h.x == o.p[0].first && h.y == o.p[0].second ) h.net = o.net;
    // For whom: the group of soft nets, 0: all the others
    auto walls = [&]( const set<int>& groups )
    {
    auto wanted = [&]( bool is, int net ) { return groups.count( is ? soft.at( net ) : 0 ) > 0; };
    #pragma omp parallel for schedule( dynamic )
    for( int c = 0; c < C; c++ ) for( int there = 0; there < PLACES; there++ ) if( used[c] )
    {
        const Class& a = classes[classes[c].in[there]];
        for( auto& o : obs ) if( wanted( isSoft( o ), o.net ) )
        {
            if( o.kind != 'v' && there <= BORDER ) for( int l = 0; l < NL; l++ ) if( o.mask >> l & 1 )
                if( const double k = from( o, c, l, there ) + o.r; k >= 0 ) wall( o.p, k + a.wide[l] / 2, c, l, there, o.net );
            if( o.kind != 't' && a.via > 0 ) if( const double v = from( o, c, NL, there ) + o.r; v >= 0 ) viaWall( o.p, v + a.via / 2 + P["margin"] / 2, c, there, o.net );
        }
        for( auto& h : holes ) if( wanted( h.net, h.net ) ) viaWall( { { h.x, h.y } }, h.r + a.drill / 2 + h.k, c, there, 0 );
    }
    };
    walls( { 0 } );
    toll.resize( C );
    for( int c = 0; c < C; c++ ) if( const Class& a = classes[c]; a.via > 0 && ( a.via - a.drill ) / 2 < P["better"] )   // else its copper keeps it off already
        for( auto& [r, p] : pasted ) for( bool least : { false, true } )
        {
            if( toll[c].empty() ) toll[c].assign( NXY, 0 );
            const float more = least ? 10 : 0.5; cellsNear( p, r + a.drill / 2 + P[least ? "paste" : "better"] - 1e-6, [&, c = c]( Cell q ) { toll[c][q] = max( toll[c][q], more ); } );
        }
    // The soft ones count like nets that are laid, till the rounds are over
    for( auto [id, group] : soft )
    {
        Net& n = nets[netIndex.at( id )];
        seen.resize( NXY ); for( int c = 0; c < C; c++ ) if( used[c] ) for( int l = 0; l <= NL; l++ )
        {
            const int map = trackMap( c, l ); vector<Cell> cells; seenId++;
            for( int there = 0; there < PLACES; there++ )
            {
                const Class& a = classes[classes[c].in[there]]; if( l == NL ? a.via <= 0 : there > BORDER ) continue;
                auto put = [&]( const Poly& p, double r ) { cellsNear( p, r, [&]( Cell q ) { if( seen[q] != seenId && ( !BORDER || there == trackPlace( c, l, q ) ) ) { seen[q] = seenId; cells.push_back( q ); } } ); };
                for( auto& o : obs ) if( o.net == id && isSoft( o ) && ( l == NL || o.mask >> l & 1 ) )
                    if( const double k = from( o, c, l, there ) + o.r; k >= 0 ) put( o.p, k + ( l == NL ? a.via : a.wide[l] ) / 2 + P["margin"] / 2 );
                if( l == NL ) for( auto& h : holes ) if( h.net == id ) put( { { h.x, h.y } }, h.r + a.drill / 2 + h.k );
            }
            for( Cell q : cells ) word( map, q ) += TAKEN;
            sort( cells.begin(), cells.end() ); n.marks.push_back( { map, move( cells ) } );
        }
    }
    // Where nets are reached
    int dead = 0, total = 0;
    struct Copper { int net, layer, cls; double half; Poly line; };   // layer NL: a via
    vector<Copper> lies;   // what the result has, for the ends that leave the grid
    for( bool again : { false, true } ) for( auto& n : nets )   // twice, as a neck may take the place where another net was to be reached
    {
        set<int> cs;
        for( auto& t : n.terms )
        {
            cs.insert( t.cluster ); if( t.necked ) continue;
            t.cells.clear();
            for( int l = 0; l < NL; l++ ) if( t.layers >> l & 1 && layerRoutable[l] )
            {
                // The allowed cell nearest to the center; for long pads others would do as well, but look worse
                double best = 1e30; Cell b = 0; int bx = lround( ( t.x - X0 ) / STEP ), by = lround( ( t.y - Y0 ) / STEP ), r = (int) ceil( 0.5 / STEP );
                for( int y = max( 0, by - r ); y <= min( NY - 1, by + r ); y++ ) for( int x = max( 0, bx - r ); x <= min( NX - 1, bx + r ); x++ )
                {
                    Cell q = x + y * NX; int o = owner[trackMap( n.cls, l )][q];
                    if( !n.may( o ) ) continue;
                    double d = hypot( cx( x ) - t.x, cy( y ) - t.y );
                    if( d < best && ( d < 0.75 * STEP || t.poly.empty() || dist( t.poly, cx( x ), cy( y ) ) == 0 ) ) { best = d; b = q; }
                }
                if( best < 1e30 ) t.cells.push_back( b + l * NXY );
            }
            if( const int thin = classes[n.cls].neck; !again && t.cells.empty() && thin >= 0 )
                for( int l = 0; l < NL && t.cells.empty(); l++ ) if( t.layers >> l & 1 && layerRoutable[l] )
                {
                    // Breadth first over what the narrow one may use, to the first place wide enough
                    map<Cell, Cell> from; vector<Cell> wave; const int narrow = trackMap( thin, l ), wide = trackMap( n.cls, l );
                    int x = lround( ( t.x - X0 ) / STEP ), y = lround( ( t.y - Y0 ) / STEP ); Cell q = x + y * NX, end = UINT32_MAX;
                    if( x < 0 || y < 0 || x >= NX || y >= NY ) continue;   // a part parked beside the board
                    if( !owner[narrow][q] || owner[narrow][q] == n.id ) { from[q] = q; wave.push_back( q ); }
                    for( size_t i = 0; i < wave.size() && end == UINT32_MAX; i++ )
                    {
                        Cell a = wave[i]; int ax = a % NX, ay = a / NX;
                        if( !owner[wide][a] || owner[wide][a] == n.id ) { end = a; break; }
                        for( int d : { 0, 2, 4, 6, 1, 3, 5, 7 } )
                        {
                            int bx = ax + DX[d], by = ay + DY[d]; if( bx < 0 || by < 0 || bx >= NX || by >= NY || hypot( bx - x, by - y ) * STEP > 3 || word( narrow, a ) >> d & 1 ) continue;
                            Cell b = bx + by * NX; int o = owner[narrow][b]; if( ( o && o != n.id ) || from.count( b ) ) continue;
                            from[b] = a; wave.push_back( b );
                        }
                    }
                    if( end == UINT32_MAX ) continue;
                    const int place = trackPlace( thin, l, end ); bool across = false;   // of a border: such a neck would have to be cut in pieces
                    for( Cell q = end; from[q] != q && !across; ) { q = from[q]; across = trackPlace( thin, l, q ) != place; }
                    if( across ) continue;
                    const Class &narrowOne = classes[classes[thin].in[place]], &mine = classes[n.cls];
                    t.necked = true; t.cells.push_back( end + l * NXY ); vector<Cell> line = { end }; while( from[line.back()] != line.back() ) line.push_back( from[line.back()] );
                    Poly run = { { cx( end % NX ), cy( end / NX ) } };
                    for( size_t i = 1; i < line.size(); i++ ) if( i + 1 == line.size() || (int64_t) line[i + 1] - line[i] != (int64_t) line[i] - line[i - 1] ) run.push_back( { cx( line[i] % NX ), cy( line[i] / NX ) } );
                    if( hypot( run.back().first - t.x, run.back().second - t.y ) > 1e-6 ) run.push_back( { t.x, t.y } );
                    lies.push_back( { n.id, l, classes[thin].in[place], narrowOne.wide[l] / 2, run } );
                    for( size_t i = 1; i < run.size(); i++ )
                        t.neck.push_back( { l, narrowOne.written[l], run[i - 1].first, run[i - 1].second, run[i].first, run[i].second } );
                    for( int c = 0; c < C; c++ ) if( used[c] ) for( int there = 0; there < PLACES; there++ )
                    {
                        const Class& other = classes[classes[c].in[there]]; const int here = classes[c].in[onLayer( there, l )];
                        const double tt = clr[TT][mine.in[place]][here] + other.wide[l] / 2, tv = clr[TV][mine.in[place]][here] + other.via / 2;
                        wall( { run[0] }, tt + classes[mine.in[trackPlace( n.cls, l, end )]].wide[l] / 2, c, l, there, n.id );
                        for( size_t i = 1; i < run.size(); i++ )
                        {
                            wall( { run[i - 1], run[i] }, tt + narrowOne.wide[l] / 2, c, l, there, n.id );
                            if( other.via > 0 ) viaWall( { run[i - 1], run[i] }, tv + narrowOne.wide[l] / 2 + P["margin"] / 2, c, there, n.id );
                        }
                    }
                }
            if( again && t.cells.empty() ) { dead++; if( talk ) cerr << "no access: " << n.name << " at " << t.x << "," << t.y << "\n"; }
        }
        n.clusters = cs.size(); if( again && n.clusters > 1 ) total += n.clusters - 1;
    }
    // Of overlapping zones the one with the higher priority has the place, with a gap if they are of different nets
    {
        vector<tuple<int, int, Net*, Pour*>> all; int k = 0;
        for( auto& n : nets ) for( auto& p : n.pours ) all.push_back( { -p.priority, k++, &n, &p } );
        sort( all.begin(), all.end() );
        vector<int> taken( (size_t) NXY * NL, 0 );
        for( auto& [a, b, n, p] : all ) cellsNear( p->outline, 0, [&, n = n, p = p]( Cell q ) { if( !taken[q + p->layer * NXY] || taken[q + p->layer * NXY] == n->id ) p->cells.push_back( q ); } ),
            cellsNear( p->outline, clr[TT][p->cls][p->cls], [&, n = n, p = p]( Cell q ) { if( !taken[q + p->layer * NXY] ) taken[q + p->layer * NXY] = n->id; } );
        // Nor is there fill in the gap of a thermal relief: from there the spokes go
        for( auto& [a, b, n, p] : all )
        {
            vector<char> gap( NXY, 0 );
            for( auto& t : n->terms ) if( t.spokes && !t.poly.empty() && t.layers >> p->layer & 1 )
                cellsNear( t.poly, ( t.spokes > 0 ? t.gap : clr[TT][p->cls][n->cls] ) + classes[p->cls].wide[p->layer] / 2, [&]( Cell q ) { gap[q] = 1; } );
            erase_if( p->cells, [&]( Cell q ) { return gap[q]; } );
            map<Cell, uint32_t> blocks; for( Cell q : p->cells ) blocks[tiled[q] / 16] |= 1 << tiled[q] % 16;
            p->blocks.assign( blocks.begin(), blocks.end() );
        }
    }
    for( auto& n : nets ) for( auto& t : n.terms ) for( auto& p : n.pours )
    {
        auto& ends = t.ends.emplace_back(); if( !( t.layers >> p.layer & 1 ) || t.spokes < 0 ) continue;
        auto add = [&]( double x, double y ) { const int X = lround( ( x - X0 ) / STEP ), Y = lround( ( y - Y0 ) / STEP ); if( X >= 0 && Y >= 0 && X < NX && Y < NY ) ends.push_back( tiled[X + Y * NX] ); };
        if( t.poly.empty() || !t.spokes ) for( int k = 0; k < max( t.spokes, 1 ); k++ ) add( t.x, t.y );
        else for( int d = 0; d < 4; d++ )
        {
            double a = ( t.angle + d * 90 ) * M_PI / 180, dx = cos( a ), dy = -sin( a ), r = 0;
            while( r < 20 && dist( t.poly, t.x + dx * r, t.y + dy * r ) < t.gap + classes[p.cls].wide[p.layer] / 2 ) r += STEP / 2;
            add( t.x + dx * r, t.y + dy * r );
        }
    }
    if( !dear.empty() )
    {
        cutAt.assign( NL, vector<uint8_t>( NXY, 0 ) ); map<pair<int, double>, int> known; int last = INT32_MIN; bool costs = false;
        for( auto& d : dear )
        {
            auto [f, isNew] = known.insert( { { d.net, d.cost }, (int) dearOf.size() } ); if( isNew ) dearOf.push_back( { (double) d.net, d.cost - 1 } );
            if( dearOf.size() > 255 ) { cerr << "too many kinds of dear copper\n"; return 2; }
            const uint8_t k = d.piece == last ? 0 : f->second; last = d.piece; costs |= d.cost != 1;   // a hole after its piece
            cellsNear( d.p, 0, [&]( Cell q ) { cutAt[d.layer][q] = k; } );
        }
        if( costs ) dearAt = cutAt;
    }
    if( talk ) cerr << NX << " x " << NY << " x " << NL << ", " << nets.size() << " nets, " << total << " connections, " << dead << " pads without access, " << now() << " s to set up\n";

    // Reading takes its time on large boards, whatever is asked for. From here on the clock counts
    const double all = ( P["seconds"] + P["tidy"] ) / 0.9, end = now() + all; stopAt = now() + P["seconds"];
    mt19937 rnd( (int) P["seed"] );
    vector<int> order; for( size_t i = 0; i < nets.size(); i++ ) if( nets[i].clusters > 1 || ( nets[i].clusters && !nets[i].pours.empty() ) ) order.push_back( i );
    shuffle( order.begin(), order.end(), rnd );
    auto span = [&]( int i ) { double a = 1e9, b = 1e9, c = -1e9, d = -1e9; for( auto& t : nets[i].terms ) { a = min( a, t.x ); b = min( b, t.y ); c = max( c, t.x ); d = max( d, t.y ); } return c - a + d - b; };
    if( P["seed"] == 1 ) stable_sort( order.begin(), order.end(), [&]( int a, int b ) { return span( a ) < span( b ); } );
    if( !order.empty() && P["wide"] > 1 )
    {
        vector<double> w; for( int i : order ) w.push_back( classes[nets[i].cls].w );
        nth_element( w.begin(), w.begin() + w.size() / 2, w.end() ); const double most = w[w.size() / 2];
        for( int i : order ) if( const double times = classes[nets[i].cls].w / most; times >= 2 ) nets[i].hop = min( times, P["wide"] );
        stable_partition( order.begin(), order.end(), [&]( int i ) { return nets[i].hop > 1; } );   // and first
    }
    vector<int> poured; for( int i : order ) if( !nets[i].pours.empty() ) poured.push_back( i );
    stable_partition( order.begin(), order.end(), [&]( int i ) { return nets[i].pours.empty(); } );
    ostringstream clashes;   // where room was short to the end
    double pres = P["pres"]; int it = 0; double searching = 0;
    if( !bundle.empty() )
    {
        int l = 0; while( l < NL - 1 && !layerRoutable[l] ) l++;
        set<int> there; stopAt = 1e30;
        for( auto& [i, p] : sideBySide( bundle, l, bundleGap ) )
        {
            there.insert( i ); laid.push_back( { i, {} } );
            for( Cell s : p.states ) laid.back().second.push_back( { (int) ( s % NXY % NX ), (int) ( s % NXY / NX ), l } );
        }
        for( auto& k : bundle[0] ) if( !there.count( k.net ) ) clashes << "aside " << nets[k.net].id << "\n";
        erase_if( order, [&]( int i ) { return !there.count( i ); } ); poured.clear();
    }
    // What was laid before and still leads from one end to the other past all that is fixed stays, till others need the room
    vector<int> fresh; int kept = 0; ostringstream unfit; map<int, Cell> stuckAt;   // by index: where a path does not fit
    map<int, pair<vector<Path>, int>> start;   // by index: what lay there, also of nets with a line open, and how many are
    for( auto& [i, corners] : laid )
    {
        Path p; bool ok = true; Net& n = nets[i]; auto [x, y, l] = corners[0];
        auto here = [&] { return x >= 0 && y >= 0 && x < NX && y < NY && ( !layerRoutable[l] || n.may( owner[trackMap( n.cls, l )][x + y * NX] ) ); };
        ok = here(); p.states.push_back( x + y * NX + l * NXY );
        for( size_t k = 1; k < corners.size() && ok; k++ )
        {
            auto [u, v, m] = corners[k];
            if( m != l ) { l = m; int o = owner[viaMap( n.cls )][x + y * NX]; ok = here() && ( !o || o == n.id ); p.states.push_back( x + y * NX + l * NXY ); }
            while( ok && ( x != u || y != v ) ) { for( int d = 0; d < 8; d++ ) if( layerRoutable[l] && DX[d] == ( u > x ) - ( u < x ) && DY[d] == ( v > y ) - ( v < y ) && word( trackMap( n.cls, l ), x + y * NX ) >> d & 1 ) ok = false;
                const Cell was = x + y * NX; x += ( u > x ) - ( u < x ); y += ( v > y ) - ( v < y ); ok = ok && here();
                if( ok && layerRoutable[l] ) if( const int o = owner[trackMap( n.cls, l )][was], v = owner[trackMap( n.cls, l )][x + y * NX]; n.passes( o, v ) && n.passes( v, o ) ) ok = false;   // from one pad to another
                p.states.push_back( x + y * NX + l * NXY ); }
        }
        if( ok ) n.paths.push_back( move( p ) ); else stuckAt.insert( { i, x + y * NX } );
    }
    for( int i : order )
    {
        Net& n = nets[i]; if( !n.pours.empty() || n.paths.empty() ) { fresh.push_back( i ); continue; }
        // Joined? Terms and paths that share a place are one
        map<Cell, int> at; vector<int> up( n.terms.size() + n.paths.size() ); map<int, int> first;
        for( size_t k = 0; k < up.size(); k++ ) up[k] = k;
        function<int( int )> top = [&]( int k ) { return up[k] == k ? k : up[k] = top( up[k] ); };
        auto put = [&]( Cell s, int k ) { auto [f, isNew] = at.insert( { s, k } ); if( !isNew ) up[top( k )] = top( f->second ); };
        for( size_t k = 0; k < n.terms.size(); k++ ) { for( Cell s : n.terms[k].cells ) put( s, k ); auto [f, isNew] = first.insert( { n.terms[k].cluster, k } ); if( !isNew ) up[top( k )] = top( f->second ); }
        for( size_t k = 0; k < n.paths.size(); k++ ) for( size_t j = 0; j < n.paths[k].states.size(); j++ )
        {
            const Cell s = n.paths[k].states[j]; put( s, n.terms.size() + k );
            if( j && n.paths[k].states[j - 1] / NXY != s / NXY ) for( int l = 0; l < NL; l++ ) put( s % NXY + l * NXY, n.terms.size() + k );   // a via is on all layers
        }
        set<int> pieces; for( size_t k = 0; k < n.terms.size(); k++ ) pieces.insert( top( k ) );
        const bool whole = pieces.size() < 2; start[i] = { n.paths, (int) pieces.size() - 1 };
        if( !whole ) { n.paths.clear(); fresh.push_back( i ); unfit << "unfit " << n.id; if( stuckAt.count( i ) ) unfit << " " << cx( stuckAt[i] % NX ) << " " << cy( stuckAt[i] / NX ); unfit << "\n"; } else { mark( n ); kept++; }
    }
    if( talk && !laid.empty() ) cerr << kept << " nets stay as they were, " << fresh.size() << " to lay\n";
    const bool gentle = P["gentle"] > 0;   // no negotiation: what finds no room at once makes some in the tidy pass, by few others giving way
    if( kept && !gentle ) pres = P["most"];   // at the first rounds' low prices all that lies there would move, and nothing be left of it
    // Where others lie already, past them if there is a way: across them it would take all these up again
    layAll( fresh, kept || gentle ? 0 : pres, kept || gentle, true, gentle ? 1e9 : 4 * P["apart"] );
    if( kept && !gentle ) { erase_if( fresh, []( int i ) { return !nets[i].open; } ); layAll( fresh, pres, false, true, 4 * P["apart"] ); }
    // What the agent says meanwhile: whole lines that are added to the file `steer`, heard between two rounds
    //   spare NET COST       as `dear` has it, for copper that is told there        keep X0 Y0 X1 Y1 LAYERS   mm, a bit mask: nothing here if there is any other way
    //   first NET            goes as it likes best and stays so: others give way    leave NET                 lays it only if room is left in the end       finish
    size_t heardTo = 0; bool finish = false, settled = false; set<int> chosen, left, again;   // indices; again: to be laid anew
    auto hear = [&]
    {
        ifstream f( steer ); if( steer.empty() || !f ) return;
        f.seekg( heardTo ); string line;
        while( getline( f, line ) && !f.eof() )
        {
            heardTo += line.size() + 1; istringstream s( line ); string w; int id; s >> w;
            auto whoLiesIn = [&]( auto in ) { for( int i : order ) for( auto& p : nets[i].paths ) if( any_of( p.states.begin(), p.states.end(), in ) ) { again.insert( i ); break; } };
            if( settled && w != "finish" ) { cerr << "late: " << line << "\n"; continue; }   // nothing would sort out any more what crosses
            if( w == "spare" && !cutAt.empty() )
            {
                double cost; s >> id >> cost; set<int> which; for( size_t k = 1; k < dearOf.size(); k++ ) if( dearOf[k][0] == id ) { dearOf[k][1] = cost - 1; which.insert( k ); }
                if( dearAt.empty() ) dearAt = cutAt;
                whoLiesIn( [&]( Cell q ) { return which.count( dearAt[q / NXY][q % NXY] ); } ); if( netIndex.count( id ) ) again.erase( netIndex[id] );
            }
            else if( w == "keep" && dearOf.size() < 255 )
            {
                double x0, y0, x1, y1; int on; s >> x0 >> y0 >> x1 >> y1 >> on; const int k = dearOf.size(); dearOf.push_back( { 0, 99 } );
                if( cutAt.empty() ) cutAt.assign( NL, vector<uint8_t>( NXY, 0 ) );
                if( dearAt.empty() ) dearAt = cutAt;
                for( int l = 0; l < NL; l++ ) if( on >> l & 1 ) cellsNear( Poly{ { x0, y0 }, { x1, y0 }, { x1, y1 }, { x0, y1 } }, 0, [&]( Cell q ) { dearAt[l][q] = k; } );
                whoLiesIn( [&]( Cell q ) { return dearAt[q / NXY][q % NXY] == k; } );
            }
            else if( ( w == "first" || w == "leave" ) && s >> id && netIndex.count( id ) )
            {
                const int i = netIndex[id]; Net& n = nets[i]; if( !count( order.begin(), order.end(), i ) || !n.pours.empty() ) { cerr << "deaf: " << line << "\n"; continue; }
                if( w == "first" ) { unmark( n ); route( n, 0.01, false ); mark( n ); chosen.insert( i ); left.erase( i ); }
                else { unmark( n ); n.paths.clear(); mark( n ); n.open = n.clusters - 1; n.hopeless = true; left.insert( i ); chosen.erase( i ); }
            }
            else if( w == "finish" ) finish = true;
            if( talk ) cerr << "heard: " << line << ", " << now() << " s\n";
        }
    };
    // Of the nets that go first those that are in each other's way: they give way to one another as any other
    auto amongChosen = [&]
    {
        set<int> out; if( chosen.size() < 2 ) return out;
        unordered_map<uint64_t, vector<int>> at;   // by map and cell
        for( int i : chosen ) for( auto& p : nets[i].paths ) for( size_t k = 0; k < p.states.size(); k++ )
        {
            const Cell q = p.states[k] % NXY; const int l = p.states[k] / NXY, c = nets[i].cls;
            if( layerRoutable[l] ) at[(uint64_t) trackMap( c, l ) * NXY + q].push_back( i );
            if( k && p.states[k - 1] / NXY != (Cell) l ) at[(uint64_t) viaMap( c ) * NXY + q].push_back( i );
        }
        for( int j : chosen ) for( auto& [m, cells] : nets[j].marks ) for( Cell q : cells ) if( auto f = at.find( (uint64_t) m * NXY + q ); f != at.end() ) for( int i : f->second ) if( i != j ) out.insert( i );
        return out;
    };
    int bad = 0, least = INT32_MAX, since = 0; double toldCuts = 0;
    for( it = 1; !gentle && it <= P["iters"] && now() < stopAt; it++ )
    {
        hear(); if( finish ) break;
        vector<int> hot; bad = 0;
        const set<int> rivals = amongChosen();
        for( int i : order ) { int k = conflicts( nets[i], true, 1 ); if( nets[i].open && !nets[i].hopeless || again.count( i ) ) k++; if( k && ( !chosen.count( i ) || rivals.count( i ) ) && !left.count( i ) ) { hot.push_back( i ); bad += k; } }
        if( talk ) cerr << expanded / 1000000 << " M; round " << it << ": " << hot.size() << " nets in conflict at " << bad << " places, " << now() << " s, " << searching << " of it searching\n";
        const bool tell = talk && now() - toldCuts > 15; if( tell ) { toldCuts = now(); cerr << "now:\n"; }
        if( tell && it > 5 )
        {
            // Where judgement would help: places that several nets want, round after round, and nets without any way
            map<pair<int, int>, map<int, int>> wanted; const int wide = max( 1, (int) lround( 3 / STEP ) );
            for( int i : hot ) for( auto& p : nets[i].paths ) for( Cell s : p.states ) if( const int l = s / NXY; layerRoutable[l] && taken( trackMap( nets[i].cls, l ), s % NXY ) > 1 && word( trackMap( nets[i].cls, l ), s % NXY ) / RAISED >= 3 )
                for( int o = 0; o < 4; o++ ) wanted[{ ( s % NXY % NX + o % 2 * wide / 2 ) / wide * 2 - o % 2, ( s % NXY / NX + o / 2 * wide / 2 ) / wide * 2 - o / 2 }][i]++;
            vector<pair<int, pair<int, int>>> most; for( auto& [at, who] : wanted ) if( who.size() > 1 ) most.push_back( { (int) who.size(), at } );
            std::sort( most.rbegin(), most.rend() ); vector<pair<int, int>> told;
            for( auto& [k, at] : most ) if( told.size() < 3 && none_of( told.begin(), told.end(), [&]( auto& o ) { return abs( o.first - at.first ) < 6 && abs( o.second - at.second ) < 6; } ) )
            {
                told.push_back( at ); cerr << "fight: " << cx( ( at.first + 1 ) * wide / 2 ) << " " << cy( ( at.second + 1 ) * wide / 2 ); for( auto [i, c] : wanted[at] ) cerr << " " << nets[i].name; cerr << "\n";
            }
            for( int i : order ) if( Net& n = nets[i]; n.open && n.hopeless && !left.count( i ) && n.pours.empty() && !n.stuck.empty() ) cerr << "noway: " << n.name << " " << cx( n.stuck[0] % NXY % NX ) << " " << cy( n.stuck[0] % NXY / NX ) << "\n";
        }
        if( tell && !cutAt.empty() )
        {
            map<int, double> cut; vector<pair<double, string>> most;
            for( auto& n : nets ) for( auto& p : n.paths ) for( size_t k = 1; k < p.states.size(); k++ ) if( const Cell s = p.states[k]; s / NXY == p.states[k - 1] / NXY )
                if( const int d = cutAt[s / NXY][s % NXY]; d && dearOf[d][0] && dearOf[d][0] != n.id ) cut[dearOf[d][0]] += STEP;
            for( auto [id, mm] : cut ) if( mm >= 5 ) most.push_back( { mm, nets[netIndex[id]].name } );
            std::sort( most.rbegin(), most.rend() ); cerr << "cuts:"; for( size_t k = 0; k < min<size_t>( most.size(), 8 ); k++ ) cerr << " " << most[k].second << " " << lround( most[k].first ); cerr << "\n";
        }
        if( bad < least ) { least = bad; since = it; }
        if( hot.empty() || ( !soft.empty() && it > since + 15 ) ) break;   // where a soft one is the only way, it never settles
        shuffle( hot.begin(), hot.end(), rnd );
        for( int i : again ) if( nets[i].pours.empty() ) { Net& n = nets[i]; unmark( n ); n.paths.clear(); mark( n ); n.open = n.clusters - 1; }   // or what nobody contests would stay
        again.clear();
        const double began = now(); layAll( hot, pres, false, it < 4, P["apart"] ); searching += now() - began;
        for( int i : hot ) nets[i].hopeless = nets[i].open && !nets[i].late;
        layAll( poured, pres, false, true, 1 );
        pres = min( pres * P["grow"], P["most"] );
    }
    stopAt = end + all / 2;   // what had no room in the end and is not laid again would all be open: that comes before beauty
    vector<int> out; ostringstream crossed;
    auto drop = [&]( int i ) { unmark( nets[i] ); nets[i].paths.clear(); nets[i].open = 0; out.push_back( i ); };
    if( !soft.empty() )
    {
        // Who is still crossed gives way, the others are as fixed as all else
        map<int, pair<Cell, vector<string>>> gone; set<int> firm;
        for( int i : order )
        {
            map<int, Cell> hit;
            for( auto& p : nets[i].paths ) for( size_t k = 0; k < p.states.size(); k++ )
            {
                const int L = p.states[k] / NXY, c = nets[i].cls; const Cell q = p.states[k] % NXY; const bool via = k && p.states[k - 1] / NXY != (Cell) L;
                for( int m : { layerRoutable[L] ? trackMap( c, L ) : -1, via ? viaMap( c ) : -1 } ) if( m >= 0 && taken( m, q ) > 1 )
                    for( auto [id, group] : soft ) if( !hit.count( group ) ) for( auto& [M, cells] : nets[netIndex[id]].marks )
                        if( M == m && binary_search( cells.begin(), cells.end(), q ) ) hit[group] = q;
            }
            for( auto [group, q] : hit ) { auto& g = gone.insert( { group, { q, {} } } ).first->second; g.second.push_back( nets[i].name ); }
        }
        for( auto [id, group] : soft ) { unmark( nets[netIndex[id]] ); if( !gone.count( group ) ) firm.insert( group ); }
        for( auto& [group, what] : gone ) { crossed << "crossed " << group << " " << cx( what.first % NX ) << " " << cy( what.first / NX ); for( auto& s : what.second ) crossed << " " << s; crossed << "\n"; }
        if( talk ) cerr << gone.size() << " of the soft ones have to go, " << now() << " s\n";
        walls( firm );
        for( int i : order )
        {
            Net& n = nets[i]; const int c = n.cls; bool ok = true; auto open = [&]( int m, Cell q ) { return !owner[m][q] || owner[m][q] == n.id; };
            for( auto& p : n.paths ) for( size_t k = 0; k < p.states.size() && ok; k++ )
            {
                const int L = p.states[k] / NXY; const Cell q = p.states[k] % NXY, was = k ? p.states[k - 1] % NXY : q;
                if( layerRoutable[L] ) ok = open( trackMap( c, L ), q );
                if( k && q == was ) ok &= open( viaMap( c ), q );
                else if( k ) for( int d = 0; d < 8; d++ ) if( was + DX[d] + DY[d] * NX == q && word( trackMap( c, L ), was ) >> d & 1 ) ok = false;
            }
            if( !ok ) drop( i );
        }
    }
    // What is still in conflict goes, the worst first, and is laid where there is room
    // Told, as that is where the plan or the placement wants a change
    map<int, map<pair<int, int>, set<string>>> fights; unordered_map<uint64_t, vector<int>> at;   // by map and cell: who is not alone there
    for( int i : order ) for( auto& p : nets[i].paths ) for( Cell s : p.states ) if( const int m = trackMap( nets[i].cls, s / NXY ); layerRoutable[s / NXY] && taken( m, s % NXY ) > 1 ) at[(uint64_t) m * NXY + s % NXY].push_back( i );
    if( !at.empty() ) for( int j : order ) for( auto& [m, cells] : nets[j].marks ) if( m % ( NL + 1 ) < NL ) for( Cell q : cells ) if( taken( m, q ) > 1 )
        if( auto f = at.find( (uint64_t) m * NXY + q ); f != at.end() ) for( int i : f->second ) if( i != j ) fights[i][{ q % NX * STEP / 2, q / NX * STEP / 2 }].insert( nets[j].name );
    for( int i : order ) for( auto& [xy, others] : fights[i] ) { clashes << "clash " << X0 + xy.first * 2 + 1 << " " << Y0 + xy.second * 2 + 1 << " " << nets[i].name; for( auto& o : others ) clashes << " " << o; clashes << "\n"; }
    while( true )
    {
        int worst = -1, k = 0;
        for( int i : order ) if( !nets[i].paths.empty() ) { int j = conflicts( nets[i], false, 1 );
                // One with a zone holds much more together: only if nothing else helps
                if( j && nets[i].pours.empty() && !chosen.count( i ) ) j += 1 << 20;
                if( j > k ) { k = j; worst = i; } }
        if( worst < 0 ) break;
        drop( worst );
    }
    stable_partition( out.begin(), out.end(), [&]( int i ) { return chosen.count( i ) > 0; } );
    for( int i : out ) { route( nets[i], 0, true ); mark( nets[i] ); }
    for( int i : left ) { route( nets[i], 0, true ); mark( nets[i] ); }
    settled = true;
    auto pourAgain = [&] { for( int i : poured ) { unmark( nets[i] ); route( nets[i], 0, true ); mark( nets[i] ); } };
    pourAgain();
    auto openNow = [&] { int o = 0; for( int i : order ) o += nets[i].open; return o; };
    auto starved = [&] { int s = 0; for( int i : poured ) s += fill( nets[i] ).starved; return s; };
    int vias, thin = starved(); double len = lengthOf( vias );
    if( talk ) cerr << "legal: " << out.size() << " nets laid again, " << openNow() << " open, " << thin << " starved, " << len << " mm, " << vias << " vias, " << now() << " s\n";
    stopAt = end;
    // From here on a via and a bend cost more: in the rounds that only keeps the nets from getting out of each other's way
    P["via"] *= P["neat"]; P["bend"] *= P["calm"]; tolled = true;
    // Each net once more, now that all others are there: shorter, fewer bends
    // A few at a time: if that cuts a zone worse than before, they go back. The zones are filled anew only if one of them got another way, and
    // once in the end, for themselves: on a large board that takes seconds each time
    auto polish = [&]
    {
        vector<int> those; for( int i : order ) if( nets[i].pours.empty() && nets[i].touched ) those.push_back( i );
        const size_t step = poured.empty() ? those.size() + 1 : 6;
        for( size_t from = 0; from < those.size() + step && now() < end; from += step )
        {
            const bool last = from >= those.size(); if( last && poured.empty() ) break;
            vector<int> some( those.begin() + min( from, those.size() ), those.begin() + min( from + step, those.size() ) );
            map<int, pair<vector<Path>, int>> old; int openBefore = openNow();
            for( int i : some ) old[i] = { nets[i].paths, nets[i].open };
            for( int i : poured ) old[i] = { nets[i].paths, nets[i].open };
            for( int i : some )
            {
                Net& n = nets[i]; unmark( n ); route( n, 0, true ); if( n.open > old[i].second ) { n.paths = old[i].first; n.open = old[i].second; } mark( n );
            }
            auto same = [&]( int i ) { const auto& was = old[i].first; const auto& is = nets[i].paths;
                return was.size() == is.size() && equal( was.begin(), was.end(), is.begin(), []( const Path& a, const Path& b ) { return a.states == b.states; } ); };
            if( !last && all_of( some.begin(), some.end(), same ) ) continue;
            anew = true; pourAgain(); anew = false;
            if( int s = starved(); openNow() <= openBefore && s <= thin ) thin = s;
            else
            {
                for( auto& [i, o] : old ) unmark( nets[i] );
                for( auto& [i, o] : old ) { nets[i].paths = o.first; nets[i].open = o.second; mark( nets[i] ); }
            }
        }
    };
    for( int k = 0; k < P["polish"]; k++ ) polish();
    // Then, for as long as there is time: a net takes a better way across others, these are laid anew, and that stands if all
    // together it is an improvement. The same finds room for what is still open
    if( P["tidy"] > 0 )
    {
        for( auto& m : field ) for( auto& w : m ) w %= RAISED;
        const double until = stopAt = min( now() + P["tidy"], end - all / 20 ); const bool cuts = any_of( poured.begin(), poured.end(), [&]( int i ) { for( auto& p : nets[i].pours ) if( layerRoutable[p.layer] ) return true; return false; } );
        auto costOf = [&]( int i )
        {
            double c = nets[i].open * 1000.0;
            for( auto& p : nets[i].paths ) for( size_t k = 1; k < p.states.size(); k++ )
            {
                Cell a = p.states[k], b = p.states[k - 1];
                if( a / NXY != b / NXY ) c += P["via"] * nets[i].hop + ( toll[nets[i].cls].empty() ? 0 : toll[nets[i].cls][a % NXY] ) + ( dearAt.empty() ? 0 : dearVia( nets[i].id, a % NXY ) );
                else c += ( ( a % NXY % NX != b % NXY % NX && a % NXY / NX != b % NXY / NX ) ? 1.41421 : 1 ) * STEP * ( layerCost[a / NXY] + ( dearAt.empty() ? 0 : dearness( nets[i].id, a / NXY, a % NXY ) ) );
                if( k + 1 < p.states.size() && a / NXY == b / NXY && (int64_t) p.states[k + 1] - a != (int64_t) a - b ) c += P["bend"];
            }
            return c;
        };
        vector<uint32_t> mine( (size_t) ( NL + 1 ) * NXY, 0 ); uint32_t mineId = 0;
        auto crossed = [&]( int v )   // whose room it takes
        {
            Net& n = nets[v]; mineId++; vector<int> out;
            for( auto& p : n.paths ) for( size_t k = 0; k < p.states.size(); k++ )
            {
                Cell s = p.states[k]; if( layerRoutable[s / NXY] ) mine[s] = mineId;
                if( k && p.states[k - 1] / NXY != s / NXY ) mine[(size_t) NL * NXY + s % NXY] = mineId;
            }
            for( int j : order ) if( j != v )
                for( auto& [m, cells] : nets[j].marks ) if( m >= trackMap( n.cls, 0 ) && m <= viaMap( n.cls ) )
                {
                    const size_t base = (size_t) ( m - trackMap( n.cls, 0 ) ) * NXY; bool hit = false;
                    for( Cell q : cells ) if( mine[base + q] == mineId ) { hit = true; break; }
                    if( hit ) { out.push_back( j ); break; }
                }
            return out;
        };
        bool loose = false;   // only as long as something is open: then it is bettered as always
        auto lack = [&] { return any_of( order.begin(), order.end(), [&]( int i ) { return nets[i].open && nets[i].pours.empty(); } ); };
        long tried = 0, better = 0; const int most = P["ripped"];
        auto improve = [&]( int v, double push )
        {
            tried++; const double slack = loose ? P["loose"] * ( rnd() % 100 ) / 100.0 : -0.3;   // mm: so much worse may stand, to get away from where nothing small helps
            map<int, pair<vector<Path>, int>> old; double was = 0, is = 0; set<int> laidNow; vector<int> todo = { v };
            auto lift = [&]( int i ) { if( !old.count( i ) ) { old[i] = { nets[i].paths, nets[i].open }; was += costOf( i ); } unmark( nets[i] ); };
            lift( v ); bool ok = true;
            while( !todo.empty() && ok )
            {
                int i = todo.back(); todo.pop_back(); Net& n = nets[i];
                bool soft = i == v; if( !soft ) { route( n, 0, true ); soft = n.open > old[i].second && !( loose && rnd() % 2 ); }   // or it stays open in the place of the other
                if( soft ) route( n, push, false );
                auto across = soft ? crossed( i ) : vector<int>();
                if( i == v && costOf( v ) > was + slack ) ok = false;
                for( int j : across ) if( laidNow.count( j ) || count( todo.begin(), todo.end(), j ) ) ok = false;
                if( (int) ( old.size() + across.size() ) > most ) ok = false;
                if( ok ) for( int j : across ) { lift( j ); todo.push_back( j ); }
                sort( todo.begin(), todo.end(), [&]( int a, int b ) { return span( a ) > span( b ); } );
                mark( n ); laidNow.insert( i ); is += costOf( i ); if( is > was + slack ) ok = false;
            }
            if( now() > stopAt ) ok = false;   // some may lie as before, across others
            for( int i : todo ) mark( nets[i] );   // only if it failed: what is below puts all back
            if( ok && cuts ) for( int i : poured )
            {
                if( !old.count( i ) ) { old[i] = { nets[i].paths, nets[i].open }; was += costOf( i ); is += costOf( i ); }
                is -= costOf( i ); unmark( nets[i] ); route( nets[i], 0, true ); mark( nets[i] ); is += costOf( i );
            }
            int s = ok && cuts ? starved() : thin;
            if( ok && is + 3 * ( s - thin ) < was + slack ) { better++; thin = s; return true; }
            for( auto& [i, o] : old ) unmark( nets[i] );
            for( auto& [i, o] : old ) { nets[i].paths = o.first; nets[i].open = o.second; mark( nets[i] ); }
            return false;
        };
        int bestOpen = openNow(); vector<pair<vector<Path>, int>> bestPaths; for( auto& n : nets ) bestPaths.push_back( { n.paths, n.open } );
        while( now() < until && ( hear(), !finish ) )
        {
            loose = P["loose"] && lack();
            shuffle( order.begin(), order.end(), rnd ); stable_partition( order.begin(), order.end(), [&]( int i ) { return nets[i].open > 0; } );
            const long before = better, had = tried;
            for( int k = 0; int i : order )
            {
                if( now() > until ) break;
                if( k++ % 8 == 0 ) for( int j : order ) if( nets[j].open && nets[j].pours.empty() && !left.count( j ) && now() < until ) improve( j, 0.05 * pow( 40, rnd() % 100 / 100.0 ) );
                if( !loose && nets[i].pours.empty() && nets[i].touched && !nets[i].open ) improve( i, 0.05 + rnd() % 100 / 200.0 );
                if( loose ) if( int o = openNow(); o < bestOpen ) { loose = lack(); bestOpen = o; bestPaths.clear(); for( auto& n : nets ) bestPaths.push_back( { n.paths, n.open } ); }
            }
            if( talk ) cerr << "tidy: " << better << " better of " << tried << ", " << openNow() << " open, " << lengthOf( vias ) << " mm, " << vias << " vias, " << now() << " s\n";
            if( tried == had || better == before && !loose && ( openNow() == 0 || P["loose"] ) ) break;
        }
        if( P["loose"] && openNow() > bestOpen ) { for( auto& n : nets ) unmark( n ); for( size_t k = 0; k < nets.size(); k++ ) { nets[k].paths = bestPaths[k].first; nets[k].open = bestPaths[k].second; mark( nets[k] ); } }
        stopAt = end;
        if( cuts ) pourAgain();
        for( int k = 0; k < P["polish"]; k++ ) polish();   // those others made way for
    }
    // Between two cells a diagonal comes some um closer to a via, an end or a corner of others than the cells are. The counters don't
    // see that; it is rare. So where it is too close, that step is closed for the class, and the net laid once more
    stopAt = max( end, now() + all / 20 );
    for( int round = 0; round < 20; round++ )
    {
        vector<int> track( (size_t) NXY * NL, -1 ), via( NXY, -1 ); map<int, set<size_t>> close; double most = 0;
        for( int i : order ) for( auto& p : nets[i].paths ) for( size_t k = 0; k < p.states.size(); k++ )
        {
            const Cell s = p.states[k]; if( layerRoutable[s / NXY] ) track[s] = i;
            if( k && p.states[k - 1] / NXY != s / NXY ) via[s % NXY] = i;
        }
        for( int c = 0; c < C; c++ ) for( int l = 0; l < NL; l++ ) for( int i : order ) for( bool v : { false, true } ) most = max( most, reach( classes[nets[i].cls], v, l, BORDER, c, l, BORDER ) );
        const int far = (int) ceil( most / STEP );
        for( int i : order ) for( size_t which = 0; which < nets[i].paths.size(); which++ ) for( size_t k = 1; k < nets[i].paths[which].states.size(); k++ )
        {
            Net& n = nets[i]; const Cell a = n.paths[which].states[k - 1], b = n.paths[which].states[k]; const int l = a / NXY; if( b / NXY != (Cell) l || !layerRoutable[l] ) continue;
            const int x = a % NXY % NX, y = a % NXY / NX, X = b % NXY % NX, Y = b % NXY / NX; if( x == X || y == Y ) continue;
            if( const int m = trackMap( n.cls, l ); taken( m, X + y * NX ) < 2 && taken( m, x + Y * NX ) < 2 ) continue;   // nobody but itself is near
            const int there = trackPlace( n.cls, l, a % NXY ); bool bad = false;
            for( int v = max( 0, y - far ); v <= min( NY - 1, y + far ) && !bad; v++ ) for( int u = max( 0, x - far ); u <= min( NX - 1, x + far ) && !bad; u++ )
            {
                const Cell q = u + v * NX; const int ofTrack = track[q + l * NXY], ofVia = via[q]; if( ( ofTrack < 0 || ofTrack == i ) && ( ofVia < 0 || ofVia == i ) ) continue;
                const double d = sqrt( segDist2( cx( u ), cy( v ), cx( x ), cy( y ), cx( X ), cy( Y ) ) ) + P["margin"];
                if( ofTrack >= 0 && ofTrack != i ) bad |= d < reach( classes[nets[ofTrack].cls], false, l, trackPlace( nets[ofTrack].cls, l, q ), n.cls, l, there );
                if( ofVia >= 0 && ofVia != i ) bad |= d < reach( classes[nets[ofVia].cls], true, l, viaPlace( nets[ofVia].cls, q ), n.cls, l, there );
            }
            if( !bad ) continue;
            for( int d = 0; d < 8; d++ ) if( DX[d] == X - x && DY[d] == Y - y ) { word( trackMap( n.cls, l ), a % NXY ) |= 1 << d; word( trackMap( n.cls, l ), b % NXY ) |= 1 << ( d + 4 ) % 8; }
            close[i].insert( which );
        }
        if( talk && !close.empty() ) cerr << close.size() << " nets with a diagonal too close to others\n";
        if( close.empty() ) break;
        for( auto& [i, paths] : close )
        {
            Net& n = nets[i]; unmark( n ); n.open += paths.size();
            for( auto w = paths.rbegin(); w != paths.rend(); w++ ) n.paths.erase( n.paths.begin() + *w );   // the rest of a net with a zone stays
            route( n, 0, true ); mark( n );
        }
        pourAgain();
    }
    // A line that is laid by a way that nobody would want is better left open and told: more than `far` times as long as straight, and by 30 mm at least
    ostringstream tooFar;
    if( P["far"] > 0 ) for( int i : order ) if( Net& n = nets[i]; n.touched )
    {
        const size_t had = n.paths.size(); unmark( n );
        erase_if( n.paths, [&]( const Path& p )
        {
            double mm = 0; int holes = 0; auto at = []( Cell s ) { return pair<double, double>{ cx( s % NXY % NX ), cy( s % NXY / NX ) }; };
            for( size_t k = 1; k < p.states.size(); k++ ) if( p.states[k] / NXY != p.states[k - 1] / NXY ) holes++; else { auto [a, b] = at( p.states[k] ); auto [c, d] = at( p.states[k - 1] ); mm += hypot( a - c, b - d ); }
            auto [a, b] = at( p.states[0] ); auto [c, d] = at( p.states.back() ); const double straight = hypot( a - c, b - d );
            if( mm < P["far"] * straight || mm < straight + 30 ) return false;
            tooFar << "far " << n.id << " " << mm << " " << holes << " " << straight << "\n"; return true;
        } );
        // What led only to such a one goes too, and then: how many pieces are left?
        for( bool again = n.paths.size() < had; again; )
        {
            again = false; map<Cell, int> met;
            for( auto& t : n.terms ) for( Cell s : t.cells ) met[s] = 2;
            for( auto& p : n.pours ) for( Cell q : p.cells ) met[q + p.layer * NXY] = 2;
            for( auto& p : n.paths ) for( Cell s : set<Cell>( p.states.begin(), p.states.end() ) ) met[s]++;
            for( size_t k = 0; k < n.paths.size() && !again; k++ ) if( met[n.paths[k].states[0]] < 2 || met[n.paths[k].states.back()] < 2 ) { n.paths.erase( n.paths.begin() + k ); again = true; }
        }
        n.open += had - n.paths.size(); mark( n );
    }
    len = lengthOf( vias );
    if( talk ) cerr << "polished: " << openNow() << " open, " << starved() << " starved, " << len << " mm, " << vias << " vias, " << now() << " s, " << expanded / 1000000 << " M cells, " << coarse / 1000000 << " M blocks\n";

    if( !start.empty() )
    {
        // Never worse than what it went on from: that, without what does not fit together any more
        const int inTheEnd = openNow(); map<int, pair<vector<Path>, int>> found;
        for( int i : order ) { found[i] = { nets[i].paths, nets[i].open }; unmark( nets[i] ); nets[i].paths.clear(); }
        for( int i : order ) if( nets[i].pours.empty() )
        {
            Net& n = nets[i]; if( auto s = start.find( i ); s != start.end() ) { n.paths = s->second.first; n.open = s->second.second; } else n.open = n.clusters - 1;
            if( !n.paths.empty() && conflicts( n, false ) ) { n.paths.clear(); n.open = n.clusters - 1; }
            mark( n );
        }
        stopAt = max( end, now() + all / 20 ); for( int i : order ) if( nets[i].pours.empty() && nets[i].paths.empty() ) { unmark( nets[i] ); route( nets[i], 0, true ); mark( nets[i] ); }
        pourAgain();
        if( openNow() < inTheEnd ) { len = lengthOf( vias ); if( talk ) cerr << "as it was: " << openNow() << " open\n"; }
        else { for( int i : order ) unmark( nets[i] ); for( int i : order ) { nets[i].paths = found[i].first; nets[i].open = found[i].second; mark( nets[i] ); } }
    }

    // What the vias are for: the same net with as few as can be, past all the others as they lie
    ostringstream reasons; int unasked = 0; stopAt = end; const double viaCost = P["via"];
    auto measure = [&]( const Net& n )
    {
        pair<int, double> m;   // vias, mm
        for( auto& p : n.paths ) for( size_t k = 1; k < p.states.size(); k++ )
        {
            const Cell a = p.states[k], b = p.states[k - 1];
            if( a / NXY != b / NXY ) m.first++; else m.second += STEP * ( a % NXY % NX != b % NXY % NX && a % NXY / NX != b % NXY / NX ? 1.41421 : 1 );
        }
        return m;
    };
    for( int i : order )
    {
        Net& n = nets[i]; const auto has = measure( n ); if( !n.touched || !n.pours.empty() || n.open || !has.first ) continue;
        if( now() > stopAt ) { unasked++; continue; }
        const auto old = n.paths; unmark( n ); P["via"] = 1000; route( n, 0, true ); P["via"] = viaCost;
        const bool looked = now() < stopAt; unasked += !looked;
        const auto least = measure( n ); if( looked ) reasons << "vias " << n.id << " " << has.first << " " << ( n.open ? has.first : least.first ) << " " << ( n.open ? 0 : least.second - has.second ) << "\n";
        n.paths = old; n.open = 0; mark( n );
    }

    auto fits = [&]( const Net& n, int l, int place, double ax, double ay, double bx, double by )
    {
        const double half = classes[classes[n.cls].in[place]].wide[l] / 2;
        for( auto& b : obs )
        {
            if( b.net == n.id || ( b.net && n.may( b.net ) ) || b.kind == 'v' || !( b.mask >> l & 1 ) ) continue;
            bool far = true; for( auto& [x, y] : b.p ) if( abs( x - ax ) < 5 || abs( y - ay ) < 5 ) { far = false; break; }
            if( far && b.p.size() > 2 ) continue;
            const double k = from( b, n.cls, l, place ); if( k + b.r < 0 ) continue;
            for( int i = 0; i <= 5; i++ ) if( dist( b.p, ax + ( bx - ax ) * i / 5, ay + ( by - ay ) * i / 5 ) < k + b.r + half ) return false;
        }
        for( auto& b : lies )
        {
            if( b.net == n.id || ( b.layer != l && b.layer != NL ) ) continue;
            const double k = clr[b.layer == NL ? TV : TT][classes[n.cls].in[place]][b.cls] + b.half + half;
            for( int i = 0; i <= 5; i++ ) if( dist( b.line, ax + ( bx - ax ) * i / 5, ay + ( by - ay ) * i / 5 ) < k - 1e-6 ) return false;
        }
        return true;
    };
    for( auto& n : nets ) for( auto& p : n.paths ) for( size_t j = 1, i = 0; j < p.states.size(); j++ )
    {
        const auto& S = p.states; const int l = S[j] / NXY; const Cell q = S[j] % NXY; auto at = [&]( Cell s ) { return pair<double, double>{ cx( s % NXY % NX ), cy( s % NXY / NX ) }; };
        if( l != (int) ( S[j - 1] / NXY ) ) { const int c = classes[n.cls].in[viaPlace( n.cls, q )]; lies.push_back( { n.id, NL, c, classes[c].via / 2, { at( q ) } } ); i = j; continue; }
        const int place = trackPlace( n.cls, l, q );
        if( j + 1 < S.size() && (int64_t) S[j + 1] - S[j] == (int64_t) S[j] - S[j - 1] && trackPlace( n.cls, l, S[j + 1] % NXY ) == place ) continue;
        const int c = classes[n.cls].in[place]; lies.push_back( { n.id, l, c, classes[c].wide[l] / 2, { at( S[i] ), at( S[j] ) } } ); i = j;
    }
    ofstream o( argv[2] ); o.precision( 10 );
    o << crossed.str() << clashes.str() << unfit.str() << tooFar.str() << reasons.str(); if( unasked ) o << "unasked " << unasked << "\n";
    o << "summary connections " << total << " open " << openNow() << " rounds " << it << " seconds " << now() << "\n";
    // Nothing is written twice, nor what the snapshot has of the net at this place, as wide or wider
    map<array<long long, 6>, double> there; int twice = 0;
    auto place = []( int net, int l, pair<double, double> a, pair<double, double> b )
    {
        auto at = []( pair<double, double> p ) { return pair<long long, long long>{ llround( p.first * 1e4 ), llround( p.second * 1e4 ) }; };
        auto p = at( a ), q = at( b ); if( q < p ) swap( p, q ); return array<long long, 6>{ net, l, p.first, p.second, q.first, q.second };
    };
    for( auto& b : obs ) if( b.net && b.kind != 'v' && b.p.size() == 2 ) for( int l = 0; l < NL; l++ ) if( b.mask >> l & 1 ) { double& r = there[place( b.net, l, b.p[0], b.p[1] )]; r = max( r, b.r ); }
    auto piece = [&]( const Net& n, const Piece& p )
    {
        if( hypot( p.ax - p.bx, p.ay - p.by ) < 1e-6 ) return;
        double& r = there[place( n.id, p.layer, { p.ax, p.ay }, { p.bx, p.by } )]; if( r > p.width / 2 - 1e-4 ) { twice++; return; }
        r = p.width / 2; o << "track " << n.id << " " << layerName[p.layer] << " " << p.width << " " << p.ax << " " << p.ay << " " << p.bx << " " << p.by << "\n";
    };
    for( int i : order )
    {
        Net& n = nets[i]; const Class& c = classes[n.cls]; if( n.open ) { o << "open " << n.id << " " << n.open << ( n.late ? " no-time" : n.hopeless ? " no-way" : " no-room" ); for( Cell s : n.stuck ) o << " " << cx( s % NXY % NX ) << " " << cy( s % NXY / NX ); o << "\n"; }
        set<Cell> vs; map<Cell, pair<double, double>> pin;
        for( auto& t : n.terms ) for( Cell s : t.cells ) pin[s] = { t.x, t.y };
        // A neck only where a line comes to its end, or that of another piece: every end of copper that is there has one, once for each piece that ends in it.
        // Written for nothing, they would be there twice as often for the next plan
        map<Cell, int> met; for( auto& t : n.terms ) if( t.necked ) { auto [f, isNew] = met.insert( { t.cells[0], t.cluster } ); if( f->second != t.cluster ) f->second = -1; }
        for( auto& p : n.paths ) for( Cell s : p.states ) if( auto f = met.find( s ); f != met.end() ) f->second = -1;
        for( auto& t : n.terms ) if( t.necked && met[t.cells[0]] == -1 ) for( auto& p : t.neck ) piece( n, p );
        set<Cell> tailed;
        for( auto& p : n.paths )
        {
            size_t i0 = 0; auto& S = p.states;
            vector<Cell> corners;
            for( size_t j = 0; j < S.size(); j++ ) if( !j || j + 1 == S.size() || (int64_t) S[j + 1] - S[j] != (int64_t) S[j] - S[j - 1] ) corners.push_back( S[j] );
            o << "laid " << n.id << " " << corners.size(); for( Cell s : corners ) o << " " << s % NXY % NX << " " << s % NXY / NX << " " << s / NXY; o << "\n";
            auto seg = [&]( double ax, double ay, double bx, double by, int l, int place ) { piece( n, { l, classes[c.in[place]].written[l], ax, ay, bx, by } ); };
            // On to the center of the pad, unless that is too close to something: the pad is reached all the same
            for( Cell e : { S.front(), S.back() } ) if( pin.count( e ) && !tailed.count( e ) )
                if( const int place = trackPlace( n.cls, e / NXY, e % NXY ); fits( n, e / NXY, place, pin[e].first, pin[e].second, cx( e % NXY % NX ), cy( e % NXY / NX ) ) )
                {
                    const int c0 = c.in[place]; lies.push_back( { n.id, (int) ( e / NXY ), c0, classes[c0].wide[e / NXY] / 2, { pin[e], { cx( e % NXY % NX ), cy( e % NXY / NX ) } } } );
                    seg( pin[e].first, pin[e].second, cx( e % NXY % NX ), cy( e % NXY / NX ), e / NXY, place ); tailed.insert( e );
                }
            // The place of a step: that of its ends, or if one is on a border that of the other
            auto placeOf = [&]( size_t j ) { const int l = S[j] / NXY, a = trackPlace( n.cls, l, S[j - 1] % NXY ), b = trackPlace( n.cls, l, S[j] % NXY ); return a == BORDER ? b : a; };
            for( size_t j = 1; j < S.size(); j++ )
            {
                bool via = S[j] / NXY != S[j - 1] / NXY;
                if( via && vs.insert( S[j] % NXY ).second ) { auto& w = classes[c.in[viaPlace( n.cls, S[j] % NXY )]].written; o << "via " << n.id << " " << w[NL] << " " << w[NL + 1] << " " << cx( S[j] % NXY % NX ) << " " << cy( S[j] % NXY / NX ) << "\n"; }
                bool last = j + 1 == S.size(), turn = last || via || (int64_t) S[j + 1] - S[j] != (int64_t) S[j] - S[j - 1] || ( BORDER && placeOf( j ) != placeOf( j + 1 ) );
                if( via ) { i0 = j; continue; }
                if( turn ) { Cell a = S[i0] % NXY, b = S[j] % NXY; seg( cx( a % NX ), cy( a / NX ), cx( b % NX ), cy( b / NX ), S[j] / NXY, placeOf( j ) ); i0 = j; }
            }
        }
    }
    if( twice && talk ) cerr << twice << " pieces not written, as they are there already\n";
}
