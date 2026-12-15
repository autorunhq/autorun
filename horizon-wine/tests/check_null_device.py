#!/usr/bin/env python3
"""Open NUL through the Horizon server's code (dlls/ntdll/unix/horizon.c): its
names, what reading and writing it does, and that nothing else is taken for it."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
horizon = (root / 'dlls/ntdll/unix/horizon.c').read_text()




start = horizon.index('static int horizon_null_open_r(')
body = horizon[start:horizon.index('static int horizon_server_handle_open_file_object(', start)]

fixture = r'''
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

struct _reent { int _errno; };
typedef struct
{
    const char *name;
    size_t structSize;
    int (*open_r)( struct _reent *, void *, const char *, int, int );
    int (*close_r)( struct _reent *, void * );
    ssize_t (*write_r)( struct _reent *, void *, const char *, size_t );
    ssize_t (*read_r)( struct _reent *, void *, char *, size_t );
    off_t (*seek_r)( struct _reent *, void *, off_t, int );
    int (*fstat_r)( struct _reent *, void *, struct stat * );
} devoptab_t;
#define HORIZON_FILE_DIRECTORY_FILE 0x00000001u
#define FILE_DELETE_ON_CLOSE 0x00001000
#define HORIZON_STATUS_SUCCESS 0
#define HORIZON_STATUS_INVALID_PARAMETER 0xc000000du
#define HORIZON_STATUS_NO_MEMORY 0xc0000017u
enum { HORIZON_SERVER_OBJECT_FILE = 1 };
struct horizon_open_file_object_request { unsigned int access, options; };
struct horizon_server_object { int type, file_fd, file_is_null; unsigned int file_access, file_options; };
struct horizon_server_handle_entry { struct horizon_server_object *object; unsigned int handle; };

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static struct horizon_server_object object;
static const devoptab_t *device;
static int no_handle, opened;
static unsigned int horizon_file_map_access( unsigned int access ) { return access; }
static unsigned int horizon_server_errno_status( int error ) { return 0xc0000000u | error; }
static int AddDevice( const devoptab_t *added ) { assert( !device ); device = added; return 9; }
static int null_open( const char *path, int flags )
{ assert( !strcmp( path, "winenull:" ) && flags == O_RDWR ); opened++; return 5; }
static int null_close( int fd ) { assert( fd == 5 ); opened--; return 0; }
#define open null_open
#define close null_close
static struct horizon_server_handle_entry *horizon_server_create_handle_locked( int type )
{
    static struct horizon_server_handle_entry entry = { &object, 0x44 };

    if (no_handle) return NULL;
    memset( &object, 0, sizeof(object) );
    object.type = type;
    return &entry;
}

@BODY@

static int named( const char *name )
{
    unsigned char wide[128];
    unsigned int i;

    for (i = 0; name[i]; i++) { wide[2 * i] = name[i]; wide[2 * i + 1] = 0; }
    return horizon_null_device_name( wide, 2 * i );
}

int main( void )
{
    struct horizon_open_file_object_request request = { 3, 0x20 }, directory = { 1, 1 }, gone = { 1, 0x1000 };
    unsigned int handle = 0;
    struct _reent reent;
    struct stat st;
    char buffer[4];

    assert( named( "\\??\\NUL" ) && named( "\\??\\nul" ) && named( "\\Device\\Null" ) );
    assert( !named( "" ) && !named( "\\??\\NULL" ) && !named( "\\??\\NU" ) && !named( "\\??\\C:\\nul" ) );
    assert( !named( "\\Device\\Afd" ) && !named( "\\??\\pipe" ) );

    assert( !horizon_server_open_null_device( &request, &handle ) && handle == 0x44 && opened == 1 );
    assert( object.file_is_null && object.file_fd == 5 && object.file_access == 3 && object.file_options == 0x20 );
    assert( !device->read_r( &reent, NULL, buffer, sizeof(buffer) ) );
    assert( device->write_r( &reent, NULL, buffer, 1234 ) == 1234 );
    assert( !device->seek_r( &reent, NULL, 100, SEEK_SET ) );
    assert( !device->fstat_r( &reent, NULL, &st ) && S_ISCHR( st.st_mode ) && !st.st_size );

    assert( horizon_server_open_null_device( &directory, &handle ) == HORIZON_STATUS_INVALID_PARAMETER );
    assert( horizon_server_open_null_device( &gone, &handle ) == HORIZON_STATUS_INVALID_PARAMETER && opened == 1 );
    no_handle = 1;
    assert( horizon_server_open_null_device( &request, &handle ) == HORIZON_STATUS_NO_MEMORY && opened == 1 );
    puts( "null device: names, reads, writes, seeks and failures passed" );
    return 0;
}
'''
with tempfile.TemporaryDirectory() as directory:
    source, test = Path(directory) / 'null.c', Path(directory) / 'null'
    source.write_text(fixture.replace('@BODY@', body))
    subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-missing-field-initializers',
                    '-fsanitize=address,undefined', '-pthread', str(source), '-o', str(test)], check=True)
    subprocess.run([str(test)], check=True)
