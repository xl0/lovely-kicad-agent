/* For history_test.py --heap: glibc's own account of the heap, every minute into the program's log. HEAP_TRIM=1: gives back what is free first. */
#include <malloc.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

static void *tell( void *nothing )
{
    for( ;; )
    {
        sleep( 60 );

        if( getenv( "HEAP_TRIM" ) )
            malloc_trim( 0 );

        struct mallinfo2 m = mallinfo2();
        char             text[256];
        char            *xml = NULL;
        size_t           size = 0;
        FILE            *f = open_memstream( &xml, &size );
        int              arenas = 0;

        malloc_info( 0, f );
        fclose( f );

        for( char *p = xml; ( p = __builtin_strstr( p, "<heap nr=" ) ); p++ )
            arenas++;

        /* the totals of all arenas come last in it; the main arena's fields of mallinfo2 say little */
        const char *last = xml, *p = xml;

        while( ( p = __builtin_strstr( p, "<system type=\"current\"" ) ) )
            last = p++;

        long system_ = 0, fast = 0, rest = 0;
        sscanf( last, "<system type=\"current\" size=\"%ld\"", &system_ );

        for( p = xml; ( p = __builtin_strstr( p, "<total type=\"fast\"" ) ); p++ )
            sscanf( p, "<total type=\"fast\" count=\"%*d\" size=\"%ld\"", &fast );

        for( p = xml; ( p = __builtin_strstr( p, "<total type=\"rest\"" ) ); p++ )
            sscanf( p, "<total type=\"rest\" count=\"%*d\" size=\"%ld\"", &rest );

        int n = snprintf( text, sizeof( text ), "HEAP in use %ld MB, free but held %ld MB, mapped %ld MB, %d arenas\n",
                          ( system_ - fast - rest ) >> 20, ( fast + rest ) >> 20, (long) ( m.hblkhd >> 20 ), arenas );
        free( xml );

        if( write( 2, text, n ) < 0 )
            return NULL;
    }
}

__attribute__( ( constructor ) ) static void begin( void )
{
    pthread_t t;
    pthread_create( &t, NULL, tell, NULL );
}
