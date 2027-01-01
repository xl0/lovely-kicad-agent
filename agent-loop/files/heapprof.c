/* For memory_test.py: who holds the heap. Preloaded; counts one allocation in some 256 KB (HEAP_SAMPLE bytes) with its call stack, glibc's malloc stays as it is.
 * On signal SIGRTMIN+7 it writes to $HEAP_OUT/PID-N: a line `heap IN_USE FREE_BUT_HELD MAPPED ARENAS` in bytes and what malloc_trim did, then `BYTES COUNT FRAME...` for each stack that holds
 * something, by estimate; a frame is FILE+OFFSET, the innermost first. The file appears whole (rename). HEAP_TRIM=1: gives back what is free first. HEAP_NO_TRIM=1: malloc_trim does nothing, to see what it is worth. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <execinfo.h>
#include <malloc.h>
#include <math.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

extern void *__libc_malloc( size_t ), *__libc_calloc( size_t, size_t ), *__libc_realloc( void *, size_t ), *__libc_memalign( size_t, size_t );
extern void  __libc_free( void * );

#define DEPTH 48
#define STACKS ( 1 << 17 )
#define LIVE ( 1 << 20 )

typedef struct { uint64_t hash; int depth; void *at[DEPTH]; double bytes, count; } STACK;
typedef struct { void *p; double weight, count; uint32_t stack; } ENTRY;

static STACK           *stacks;
static ENTRY           *live;            /* open addressing, a freed one moves the rest up */
static _Atomic uint16_t near[1 << 20];   /* how many sampled blocks have this hash: a free looks further only if any */
static pthread_mutex_t  lock = PTHREAD_MUTEX_INITIALIZER;
/* malloc_trim, KiCad's own calls too: how many, the longest, all together; and the longest that the main thread, and any, waited in an allocation meanwhile. us */
static atomic_int       trimming;
static atomic_long      trims, trim_longest, trim_all, main_waited, any_waited;
static double           mean = 256 << 10;
static atomic_int       ready;
static __thread int64_t left __attribute__( ( tls_model( "initial-exec" ) ) );
static __thread int     inside __attribute__( ( tls_model( "initial-exec" ) ) );
static __thread uint64_t dice __attribute__( ( tls_model( "initial-exec" ) ) );

static uint64_t mix( uint64_t x ) { x ^= x >> 31; x *= 0x9e3779b97f4a7c15u; x ^= x >> 29; x *= 0xbf58476d1ce4e5b9u; return x ^ x >> 32; }

static int64_t next_gap( void )
{
    if( !dice )
        dice = mix( (uintptr_t) &dice ) | 1;

    dice ^= dice << 13; dice ^= dice >> 7; dice ^= dice << 17;
    return (int64_t) ( -log( ( (double) ( dice >> 11 ) + 1 ) / 9007199254740993.0 ) * mean ) + 1;
}

static void *took( void *p, size_t size )
{
    if( ( left -= size ) >= 0 || !p || inside || !atomic_load_explicit( &ready, memory_order_acquire ) )
        return p;

    inside = 1;
    void *at[DEPTH + 2];
    int   n = backtrace( at, DEPTH + 2 ) - 2;   /* not this one, nor malloc */

    if( n > 0 && dice )   /* the first of a thread only starts its count */
    {
        uint64_t h = n;

        for( int i = 0; i < n; i++ )
            h = mix( h ^ (uintptr_t) at[i + 2] );

        double weight = 1 / -expm1( -(double) size / mean );
        pthread_mutex_lock( &lock );
        uint32_t s = h % STACKS;

        while( stacks[s].depth && stacks[s].hash != h )
            s = ( s + 1 ) % STACKS;

        if( !stacks[s].depth )
        {
            stacks[s].hash = h;
            stacks[s].depth = n;
            memcpy( stacks[s].at, at + 2, n * sizeof( void * ) );
        }

        uint64_t k = mix( (uintptr_t) p );
        atomic_fetch_add( &near[k >> 44], 1 );
        uint32_t e = k % LIVE;

        while( live[e].p )
            e = ( e + 1 ) % LIVE;

        live[e] = (ENTRY){ p, weight * size, weight, s };
        stacks[s].bytes += weight * size;
        stacks[s].count += weight;
        pthread_mutex_unlock( &lock );
    }

    left = next_gap();
    inside = 0;
    return p;
}

static void gone( void *p )
{
    if( !p || !atomic_load_explicit( &ready, memory_order_acquire ) )
        return;

    uint64_t k = mix( (uintptr_t) p );

    if( !atomic_load( &near[k >> 44] ) )
        return;

    pthread_mutex_lock( &lock );
    uint32_t e = k % LIVE;

    while( live[e].p && live[e].p != p )
        e = ( e + 1 ) % LIVE;

    if( live[e].p )
    {
        stacks[live[e].stack].bytes -= live[e].weight;
        stacks[live[e].stack].count -= live[e].count;
        atomic_fetch_sub( &near[k >> 44], 1 );

        for( uint32_t f = ( e + 1 ) % LIVE; live[f].p; f = ( f + 1 ) % LIVE )
        {
            uint32_t home = mix( (uintptr_t) live[f].p ) % LIVE;

            if( ( f - home ) % LIVE >= ( f - e ) % LIVE )
            {
                live[e] = live[f];
                e = f;
            }
        }

        live[e].p = NULL;
    }

    pthread_mutex_unlock( &lock );
}

static long now( void )
{
    struct timespec t;
    clock_gettime( CLOCK_MONOTONIC, &t );
    return t.tv_sec * 1000000 + t.tv_nsec / 1000;
}

static void most( atomic_long *to, long us )
{
    for( long had = *to; us > had && !atomic_compare_exchange_weak( to, &had, us ); )
        ;
}

static void waited( long begun )
{
    long us = now() - begun;
    most( &any_waited, us );

    if( gettid() == getpid() )
        most( &main_waited, us );
}

/* an allocation that meets a malloc_trim is timed */
#define TIMED( call ) ( { long begun = atomic_load_explicit( &trimming, memory_order_relaxed ) ? now() : 0; __typeof__( call ) r = call; if( begun ) waited( begun ); r; } )

int malloc_trim( size_t pad )
{
    static int ( *real )( size_t );

    if( getenv( "HEAP_NO_TRIM" ) )
        return 0;

    if( !real )
        real = dlsym( RTLD_NEXT, "malloc_trim" );

    long begun = now();
    atomic_fetch_add( &trimming, 1 );
    int r = real( pad );
    atomic_fetch_sub( &trimming, 1 );
    long us = now() - begun;
    atomic_fetch_add( &trims, 1 );
    atomic_fetch_add( &trim_all, us );
    most( &trim_longest, us );
    return r;
}

void *malloc( size_t n ) { return took( TIMED( __libc_malloc( n ) ), n ); }
void *calloc( size_t a, size_t b ) { return took( TIMED( __libc_calloc( a, b ) ), a * b ); }
void  free( void *p ) { gone( p ); (void) TIMED( ( __libc_free( p ), 0 ) ); }
void *memalign( size_t a, size_t n ) { return took( __libc_memalign( a, n ), n ); }
void *aligned_alloc( size_t a, size_t n ) { return took( __libc_memalign( a, n ), n ); }
int   posix_memalign( void **p, size_t a, size_t n ) { *p = took( __libc_memalign( a, n ), n ); return *p || !n ? 0 : ENOMEM; }

void *realloc( void *p, size_t n )
{
    gone( p );   /* before: another thread may get the address */
    return took( TIMED( __libc_realloc( p, n ) ), n );
}

static void write_out( const char *path )
{
    char *xml = NULL, temporary[600];
    size_t size = 0;
    FILE *f = open_memstream( &xml, &size );
    int   arenas = 0;
    long  held = 0, fast = 0, rest = 0;

    malloc_info( 0, f );
    fclose( f );

    for( char *p = xml; ( p = strstr( p, "<heap nr=" ) ); p++ )
        arenas++;

    /* the totals of all arenas come last */
    for( char *p = xml; ( p = strstr( p, "<system type=\"current\"" ) ); p++ )
        sscanf( p, "<system type=\"current\" size=\"%ld\"", &held );

    for( char *p = xml; ( p = strstr( p, "<total type=\"fast\"" ) ); p++ )
        sscanf( p, "<total type=\"fast\" count=\"%*d\" size=\"%ld\"", &fast );

    for( char *p = xml; ( p = strstr( p, "<total type=\"rest\"" ) ); p++ )
        sscanf( p, "<total type=\"rest\" count=\"%*d\" size=\"%ld\"", &rest );

    snprintf( temporary, sizeof( temporary ), "%s.part", path );

    if( !( f = fopen( temporary, "w" ) ) )
        return;

    fprintf( f, "heap %ld %ld %ld %d %ld %ld %ld %ld %ld\n", held - fast - rest, fast + rest, (long) mallinfo2().hblkhd, arenas, (long) trims,
             (long) trim_longest, (long) trim_all, (long) main_waited, (long) any_waited );
    pthread_mutex_lock( &lock );

    for( int s = 0; s < STACKS; s++ )
    {
        if( stacks[s].depth && stacks[s].count > 0.5 )
        {
            fprintf( f, "%.0f %.0f", stacks[s].bytes, stacks[s].count );

            for( int i = 0; i < stacks[s].depth; i++ )
            {
                Dl_info info;

                if( dladdr( stacks[s].at[i], &info ) && info.dli_fname )
                    fprintf( f, " %s+%lx", info.dli_fname, (long) ( (char *) stacks[s].at[i] - (char *) info.dli_fbase - 1 ) );
            }

            fputc( '\n', f );
        }
    }

    pthread_mutex_unlock( &lock );
    fclose( f );
    rename( temporary, path );
    free( xml );
}

static void *serve( void *signals )
{
    inside = 1;   /* what this thread takes isn't counted: it holds the lock */
    char path[500];

    for( int n = 0, got;; n++ )
    {
        sigwait( signals, &got );

        if( got == SIGRTMIN + 8 || getenv( "HEAP_TRIM" ) )
            malloc_trim( 0 );

        if( got == SIGRTMIN + 8 )
            continue;

        snprintf( path, sizeof( path ), "%s/%d-%d", getenv( "HEAP_OUT" ), getpid(), n );
        write_out( path );
    }

    return NULL;
}

__attribute__( ( constructor ) ) static void begin( void )
{
    static sigset_t signals;
    pthread_t       t;
    void           *warm[4];

    if( !getenv( "HEAP_OUT" ) )
        return;

    if( getenv( "HEAP_SAMPLE" ) )
        mean = atof( getenv( "HEAP_SAMPLE" ) );

    backtrace( warm, 4 );   /* loads libgcc, which allocates */
    stacks = mmap( NULL, STACKS * sizeof( STACK ), PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0 );
    live = mmap( NULL, LIVE * sizeof( ENTRY ), PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0 );
    sigemptyset( &signals );
    sigaddset( &signals, SIGRTMIN + 7 );
    sigaddset( &signals, SIGRTMIN + 8 );   /* only malloc_trim */
    pthread_sigmask( SIG_BLOCK, &signals, NULL );   /* every thread begun later, too: only `serve` takes it */
    atomic_store_explicit( &ready, 1, memory_order_release );
    pthread_create( &t, NULL, serve, &signals );
}
