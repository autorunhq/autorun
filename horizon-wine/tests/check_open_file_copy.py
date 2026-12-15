#!/usr/bin/env python3
"""Run horizon_open_file_copy (dlls/ntdll/unix/horizon.c) against a table of
open handles: a reader gets a copy of a file that the program has open to read
and write, as long as the file and no longer. No other handle gives one, and
nothing is left open when the copy cannot be made. Also checks which opens ask
for a copy at all."""
from pathlib import Path
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
horizon = (root / 'dlls/ntdll/unix/horizon.c').read_text()


def function(source, name):
    start = source.index(name)
    brace = source.index('{', start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


# Only an open that reads data and changes nothing: not one for attributes, or
# to delete or rename the file, which a copy would not help.
condition = re.search(r'if \((.*?horizon_open_file_copy\( filename \)\) != -1)\)\n', horizon, re.S).group(1)
assert '(horizon_file_map_access( request->access ) & 0x0001)' in condition
assert '(flags & O_ACCMODE) == O_RDONLY' in condition and '!(flags & O_TRUNC)' in condition

fixture = r'''
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>

typedef int LONG;
#define HORIZON_MEMFILE_PAGE_SIZE 0x1000
enum { HORIZON_SERVER_OBJECT_FILE = 1, HORIZON_SERVER_OBJECT_MAPPING };
struct horizon_server_object { int type, file_fd, file_is_dir; unsigned int file_access; const char *file_name; };
struct horizon_server_handle_entry { struct horizon_server_object *object; struct horizon_server_handle_entry *next; };
struct horizon_memfile { unsigned char *data; size_t size, length; };

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static struct horizon_server_handle_entry *horizon_server_handles;
static struct horizon_memfile memfile;
static long long card_size;
static int creates, open_copies, copies, fail_create, fail_copy, traces;

static int horizon_unix_path_equal( const char *a, const char *b ) { return !strcasecmp( a, b ); }
static void wine_nx_runtime_trace( const char *msg ) { assert( strstr( msg, "open for writing" ) ); traces++; }
static int horizon_memfile_create( unsigned long long size, int reserve )
{
    assert( !reserve && size && !(size % HORIZON_MEMFILE_PAGE_SIZE) );
    if (fail_create) return -1;
    creates++; open_copies++;
    free( memfile.data );
    memfile.data = calloc( 1, size );
    memfile.size = memfile.length = size;
    return 70;
}
static struct horizon_memfile *horizon_memfile_from_fd( int fd ) { assert( fd == 70 ); return &memfile; }
static int test_close( int fd ) { assert( fd == 70 ); open_copies--; return 0; }
static int test_fstat( int fd, struct stat *st ) { assert( fd == 5 ); memset( st, 0, sizeof(*st) ); st->st_size = card_size; return 0; }
int wine_nx_sd_copy_open_file( int fd, void *buf, size_t size )
{
    /* The file must not be closed meanwhile: the server's lock is held. */
    assert( fd == 5 && size == (size_t)card_size && pthread_mutex_trylock( &horizon_server_objects_mutex ) );
    copies++;
    if (fail_copy) return 0;
    memset( buf, 'x', size );
    return 1;
}
#define close test_close
#define fstat test_fstat

@BODY@

/* What a reader of sdmc:/save.bin gets while this handle is open. */
static int reader( struct horizon_server_object object )
{
    struct horizon_server_object elsewhere = { HORIZON_SERVER_OBJECT_FILE, 8, 0, 0x0007, "sdmc:/other.bin" };
    struct horizon_server_handle_entry second = { &object, NULL }, first = { &elsewhere, &second };
    int fd;

    horizon_server_handles = &first;
    creates = copies = traces = 0;
    fd = horizon_open_file_copy( "sdmc:/SAVE.bin" );
    assert( !pthread_mutex_trylock( &horizon_server_objects_mutex ) );
    pthread_mutex_unlock( &horizon_server_objects_mutex );
    assert( open_copies == (fd != -1) && traces == (fd != -1) );
    if (fd != -1) open_copies--;
    return fd;
}

#define FILE_HANDLE( fd, access, name ) (struct horizon_server_object){ HORIZON_SERVER_OBJECT_FILE, fd, 0, access, name }

int main( void )
{
    const char *name = "sdmc:/save.bin";
    static const long long sizes[] = { 0, 1, 0x1000, 57677, HORIZON_FILE_COPY_MAX_SIZE };

    for (unsigned int i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++)
    {
        card_size = sizes[i];
        assert( reader( FILE_HANDLE( 5, 0x0003, name ) ) == 70 && copies == 1 );
        assert( memfile.length == (size_t)card_size && memfile.size > memfile.length );
        assert( !card_size || (memfile.data[0] == 'x' && memfile.data[card_size - 1] == 'x') );
        assert( !memfile.data[card_size] );
    }

    /* Too large; nothing is set aside for it. */
    card_size = HORIZON_FILE_COPY_MAX_SIZE + 1ll;
    assert( reader( FILE_HANDLE( 5, 0x0003, name ) ) == -1 && !creates );
    card_size = 100;
    /* A handle that only writes cannot be read from: a log, say. Nothing is set aside either. */
    assert( reader( FILE_HANDLE( 5, 0x0006, name ) ) == -1 && !creates && !copies );
    /* One that only reads, another file, a closed one, a directory, a section. */
    assert( reader( FILE_HANDLE( 5, 0x0001, name ) ) == -1 && !creates );
    assert( reader( FILE_HANDLE( 5, 0x0003, "sdmc:/save.bin2" ) ) == -1 && !creates );
    assert( reader( FILE_HANDLE( 5, 0x0003, NULL ) ) == -1 && !creates );
    assert( reader( FILE_HANDLE( -1, 0x0003, name ) ) == -1 && !creates );
    assert( reader( (struct horizon_server_object){ HORIZON_SERVER_OBJECT_FILE, 5, 1, 0x0003, name } ) == -1 && !creates );
    assert( reader( (struct horizon_server_object){ HORIZON_SERVER_OBJECT_MAPPING, 5, 0, 0x0003, name } ) == -1 && !creates );

    /* No memory, and a card that gives less: refused, and nothing stays open. */
    fail_create = 1;
    assert( reader( FILE_HANDLE( 5, 0x0003, name ) ) == -1 && !copies );
    fail_create = 0;
    fail_copy = 1;
    assert( reader( FILE_HANDLE( 5, 0x0003, name ) ) == -1 && copies == 1 );

    free( memfile.data );
    printf( "a reader gets a copy of a file open to read and write, and of no other; failures leave nothing open\n" );
    return 0;
}
'''

start = horizon.index('#define HORIZON_FILE_COPY_MAX_SIZE')
body = horizon[start:horizon.index('static int horizon_open_file_copy', start)] + \
    function(horizon, 'static int horizon_open_file_copy')

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    source = tmp / 'open_file_copy.c'
    source.write_text(fixture.replace('@BODY@', body))
    binary = tmp / 'open_file_copy'
    subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-address', '-fsanitize=address,undefined',
                    '-pthread', '-o', str(binary), str(source)], check=True)
    out = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
    print(out.stdout.strip())
