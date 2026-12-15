#!/usr/bin/env python3
"""CopyFileW (dlls/kernelbase/file.c) refuses to copy a file onto itself, and
tells by the object ids FSCTL_GET_OBJECT_ID gives. The card has no inode numbers
to make one from, so every file was the same file and none that existed could be
replaced. Run kernelbase's is_same_file on the ids the unix side makes now."""
from pathlib import Path
import os
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]


def function(path, name):
    source = (root / path).read_text()
    start = source.index(name)
    end = source.index('{', start) + 1
    depth = 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


ntdll = (root / 'dlls/ntdll/unix/file.c').read_text()
start = ntdll.index('    case FSCTL_GET_OBJECT_ID:')
case = ntdll[start:ntdll.index('    case FSCTL_SET_SPARSE:', start)]

fixture = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

typedef int NTSTATUS, BOOL;
typedef unsigned int ULONG;
typedef unsigned long long ULONGLONG;
typedef const char *HANDLE;   /* a handle here is the file's path */
typedef struct { unsigned char ObjectId[16], rest[48]; } FILE_OBJECTID_BUFFER;
typedef struct { int status; } IO_STATUS_BLOCK;
enum { STATUS_SUCCESS, STATUS_BUFFER_TOO_SMALL = 1, STATUS_OBJECT_TYPE_MISMATCH = 2, FSCTL_GET_OBJECT_ID = 3 };
#define __SWITCH__

static ino_t inode;
static int server_get_unix_fd( HANDLE handle, int access, int *fd, int *needs_close, void *type, void *options )
{ (void)handle; (void)access; (void)type; (void)options; *fd = 5; *needs_close = 1; return 0; }
static NTSTATUS server_get_unix_name( HANDLE handle, char **name )
{ if (!*handle) return STATUS_OBJECT_TYPE_MISMATCH; *name = strdup( handle ); return 0; }
static int card_fstat( int fd, struct stat *st )
{ assert( fd == 5 ); memset( st, 0, sizeof(*st) ); st->st_ino = inode; return 0; }   /* as libnx */
#define fstat card_fstat
#define close( fd ) ((void)(fd))

@PATH_ID@

static NTSTATUS NtFsControlFile( HANDLE handle, int event, void *apc, void *context, IO_STATUS_BLOCK *io, int code,
                                 void *in, ULONG in_size, void *out_buffer, ULONG out_size )
{
    NTSTATUS status = 0;
    ULONG size = 0;

    (void)event; (void)apc; (void)context; (void)io; (void)in; (void)in_size;
    switch (code)
    {
@CASE@
    }
    assert( status || size == out_size );
    return status;
}

@SAME@

int main( void )
{
    const char *save = "sdmc:/switch/wine/drive_c/Game/save.dat", *temp = "sdmc:/switch/wine/drive_c/Game/save.tmp";

    assert( !is_same_file( save, temp ) );       /* a save replaced by its new copy */
    assert( is_same_file( save, save ) );
    assert( is_same_file( save, "sdmc:/switch/wine/DRIVE_C/Game/SAVE.dat" ) );
    assert( !is_same_file( "a/bc", "ab/c" ) && !is_same_file( "a", "b" ) );
    assert( !is_same_file( save, "" ) );         /* a handle without a name is no file's */
    inode = 7;                                   /* a file system that has inode numbers */
    assert( is_same_file( save, temp ) );
    puts( "file identity: other files, the same one in any case, and real inode numbers passed" );
    return 0;
}
'''
with tempfile.TemporaryDirectory() as directory:
    source, test = Path(directory) / 'identity.c', Path(directory) / 'identity'
    source.write_text(fixture.replace('@PATH_ID@', function('dlls/ntdll/unix/file.c', 'static NTSTATUS horizon_file_path_id('))
                      .replace('@CASE@', case).replace('@SAME@', function('dlls/kernelbase/file.c', 'static BOOL is_same_file(')))
    subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-pointer-sign',
                    '-fsanitize=address,undefined', str(source), '-o', str(test)], check=True)
    subprocess.run([str(test)], check=True)
