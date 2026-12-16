#!/usr/bin/env python3
"""Run the Horizon server's get_handle_fd handler
(horizon_server_handle_get_handle_fd in dlls/ntdll/unix/horizon.c) on file
handles opened with the access masks programs use, and check which of them the
client may keep in its fd cache.

A cached copy keeps the file open, and Horizon can neither rename nor delete an
open file, so only a handle that can do neither is cached. Without the cache,
every seek and read on a file is a round trip to the server thread: The Sims
seeks in its .far archives over two million times while it loads.

A cached copy also holds a slot of the table of 1,024 descriptors, so caching
stops at half of it, and a full table is an error of that one request."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
horizon = (root / 'dlls/ntdll/unix/horizon.c').read_text()
access = (root / 'dlls/ntdll/unix/horizon_file_access.h').read_text()


def function(source, name):
    start = source.index(name)
    brace = source.index('{', start)
    depth = 1
    end = brace + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


fixture = r'''
#include <assert.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <unistd.h>

#define HORIZON_STATUS_INVALID_HANDLE 0xc0000008u
#define HORIZON_STATUS_OBJECT_TYPE_MISMATCH 0xc0000024u
#define HORIZON_STATUS_BAD_DEVICE_TYPE 0xc00000cbu
#define HORIZON_STATUS_TOO_MANY_OPENED_FILES 0xc000011fu
#define HORIZON_FD_TYPE_FILE 1
#define HORIZON_FD_TYPE_SOCKET 3
#define HORIZON_FD_TYPE_CHAR 5
#define FILE_READ_DATA 0x0001
#define FILE_WRITE_DATA 0x0002
#define FILE_APPEND_DATA 0x0004
enum { HORIZON_SERVER_OBJECT_FILE = 1, HORIZON_SERVER_OBJECT_MAPPING, HORIZON_SERVER_OBJECT_SOCK,
       HORIZON_SERVER_OBJECT_NAMED_PIPE, HORIZON_SERVER_OBJECT_DEVICE };

struct horizon_server_request_header { unsigned int req, request_size, reply_size; };
struct horizon_server_reply_header { unsigned int error, reply_size; };
struct horizon_get_handle_fd_request { struct horizon_server_request_header header; unsigned int handle; };
struct horizon_get_handle_fd_reply
{
    struct horizon_server_reply_header header;
    int type;
    int cacheable;
    unsigned int access;
    unsigned int options;
};
struct horizon_server_connection { int reply_fd; };
struct horizon_server_object { int type, file_fd, file_is_dir; unsigned int file_access, file_options; int file_is_null; };
struct horizon_server_handle_entry { struct horizon_server_object *object; };

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static struct horizon_server_handle_entry entry;
static struct horizon_get_handle_fd_reply last_reply;
static int queued_fd = -1, next_slot = 9, real_table;

static struct horizon_server_handle_entry *horizon_server_find_handle_locked( unsigned int handle )
{
    return handle == 0x40 ? &entry : NULL;
}

static int horizon_server_queue_fd( int fd, unsigned int handle )
{
    (void)handle;
    if (real_table) next_slot = dup( fd );  /* the host hands out the lowest free one too */
    if (next_slot != -1) queued_fd = fd;
    return next_slot;
}

static int horizon_server_write_reply( int fd, const void *reply, unsigned int size,
                                       const void *data, unsigned int data_size )
{
    (void)fd; (void)data; (void)data_size;
    assert( size == sizeof(last_reply) );
    memcpy( &last_reply, reply, size );
    return 0;
}

static void horizon_server_sync_lock( const struct horizon_server_connection *connection )
{
    (void)connection;
    pthread_mutex_lock( &horizon_server_objects_mutex );
}
static int horizon_server_sync_reply( struct horizon_server_connection *connection, const void *reply,
                                      size_t size, const void *data, size_t data_size )
{
    return horizon_server_write_reply( connection->reply_fd, reply, size, data, data_size );
}

@BODY@

/* The reply to get_handle_fd for a file opened with this access and these options. */
static struct horizon_get_handle_fd_reply file_fd( unsigned int access, unsigned int options )
{
    struct horizon_server_object object = { HORIZON_SERVER_OBJECT_FILE, 7, 0,
                                            horizon_file_map_access( access ), options, 0 };
    struct horizon_get_handle_fd_request request = { { 0, 0, 0 }, 0x40 };
    struct horizon_server_connection connection = { 3 };

    entry.object = &object;
    queued_fd = -1;
    assert( !horizon_server_handle_get_handle_fd( &connection, (const unsigned char *)&request ) );
    assert( !last_reply.header.error && last_reply.type == HORIZON_FD_TYPE_FILE );
    assert( queued_fd == 7 && last_reply.access == object.file_access );
    return last_reply;
}

/* The null device is a file to the server and a character device to the program. */
static void null_device( void )
{
    struct horizon_server_object object = { HORIZON_SERVER_OBJECT_FILE, 7, 0, FILE_READ_DATA, 0x60, 1 };
    struct horizon_get_handle_fd_request request = { { 0, 0, 0 }, 0x40 };
    struct horizon_server_connection connection = { 3 };

    entry.object = &object;
    assert( !horizon_server_handle_get_handle_fd( &connection, (const unsigned char *)&request ) );
    assert( !last_reply.header.error && last_reply.type == HORIZON_FD_TYPE_CHAR && queued_fd == 7 );
}

/* What a request for this kind of handle answers when the table is full. */
static void table_full( int type )
{
    struct horizon_server_object object = { type, 7, 0, FILE_READ_DATA, 0x60, 0 };
    struct horizon_get_handle_fd_request request = { { 0, 0, 0 }, 0x40 };
    struct horizon_server_connection connection = { 3 };

    entry.object = &object;
    queued_fd = next_slot = -1;
    assert( !horizon_server_handle_get_handle_fd( &connection, (const unsigned char *)&request ) );
    assert( last_reply.header.error == HORIZON_STATUS_TOO_MANY_OPENED_FILES && !last_reply.cacheable );
    assert( queued_fd == -1 );
    next_slot = 9;
}

/* A program that opens files and reads each, with a real table of 1,024: how
 * many it gets to before the table is full. The client keeps a cached copy and
 * closes any other. */
static int files_until_full( void )
{
    struct horizon_server_object object = { HORIZON_SERVER_OBJECT_FILE, -1, 0, FILE_READ_DATA, 0x60, 0 };
    struct horizon_get_handle_fd_request request = { { 0, 0, 0 }, 0x40 };
    struct horizon_server_connection connection = { 3 };
    struct rlimit limit = { 1024, 1024 };
    int files = 0, cached = 0;

    assert( !setrlimit( RLIMIT_NOFILE, &limit ) );
    entry.object = &object;
    real_table = 1;
    while ((object.file_fd = open( "/dev/null", O_RDONLY )) != -1)
    {
        assert( !horizon_server_handle_get_handle_fd( &connection, (const unsigned char *)&request ) );
        if (last_reply.header.error) break;
        if (last_reply.cacheable) cached++;
        else close( next_slot );
        files++;
    }
    assert( cached > 200 && cached <= HORIZON_FD_CACHE_SLOTS / 2 );
    for (int fd = 3; fd < 1024; fd++) close( fd );
    return files;
}

int main( void )
{
    int files;

    /* CreateFileW( GENERIC_READ ): The Sims's .far archives. Cached. */
    assert( file_fd( 0x80100080, 0x60 ).cacheable );
    /* FILE_READ_DATA | SYNCHRONIZE, and an attributes query. Cached. */
    assert( file_fd( 0x00100001, 0x60 ).cacheable );
    assert( file_fd( 0x00100080, 0x60 ).cacheable );

    /* GENERIC_WRITE, read and write, appending: a write handle stays uncached. */
    assert( !file_fd( 0x40100080, 0x60 ).cacheable );
    assert( !file_fd( 0xc0100080, 0x60 ).cacheable );
    assert( !file_fd( 0x00100004, 0x60 ).cacheable );
    /* DELETE can rename or delete the file through the handle; so can GENERIC_ALL. */
    assert( !file_fd( 0x80110080, 0x60 ).cacheable );
    assert( !file_fd( 0x10000000, 0x60 ).cacheable );
    /* FILE_DELETE_ON_CLOSE deletes it when the last handle closes. */
    assert( !file_fd( 0x80100080, 0x60 | 0x1000 ).cacheable );

    null_device();

    /* Caching stops at half of the table. */
    next_slot = HORIZON_FD_CACHE_SLOTS - 1;
    assert( file_fd( 0x80100080, 0x60 ).cacheable );
    next_slot = HORIZON_FD_CACHE_SLOTS;
    assert( !file_fd( 0x80100080, 0x60 ).cacheable );

    /* A full table fails the request, whatever the handle is, and ends nothing. */
    table_full( HORIZON_SERVER_OBJECT_FILE );
    table_full( HORIZON_SERVER_OBJECT_SOCK );
    table_full( HORIZON_SERVER_OBJECT_NAMED_PIPE );

    files = files_until_full();
    assert( files > 700 );  /* 510 with a copy kept for every one */
    printf( "read-only file handles cached up to half the table, %d files open at once; "
            "write, delete and delete-on-close handles not\n", files );
    return 0;
}
'''

body = '\n\n'.join([
    function(access, 'static inline unsigned int horizon_file_map_access'),
    next(line for line in horizon.splitlines() if line.startswith('#define HORIZON_FD_CACHE_SLOTS')),
    function(horizon, 'static int horizon_server_handle_get_handle_fd'),
])

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    source = tmp / 'fd_cache.c'
    source.write_text(fixture.replace('@BODY@', body))
    binary = tmp / 'fd_cache'
    subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                    '-o', str(binary), str(source)], check=True)
    out = subprocess.run([str(binary)], check=True, capture_output=True, text=True)
    print(out.stdout.strip())
