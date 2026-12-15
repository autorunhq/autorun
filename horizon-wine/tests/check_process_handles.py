#!/usr/bin/env python3
"""Open this process by its id and use the handle: what the in-process server
(dlls/ntdll/unix/horizon.c) says of it, and reading and writing memory through
it (dlls/ntdll/unix/virtual.c)."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
server = (root / 'dlls/ntdll/unix/horizon.c').read_text()
virtual = (root / 'dlls/ntdll/unix/virtual.c').read_text()


def cut(source, start, end='\n}\n'):
    first = source.index(start)
    return source[first:source.index(end, first) + len(end)]


code = '\n'.join([
    cut(server, 'struct horizon_get_process_info_reply\n', '\n};\n'),
    cut(server, 'static unsigned int horizon_process_map_access('),
    cut(server, 'static unsigned int horizon_server_check_process_handle_locked('),
    cut(server, 'struct horizon_process_handle_request\n', '\n};\n'),
    cut(server, 'static int horizon_server_handle_process_memory('),
    cut(server, 'static int horizon_server_handle_get_process_info('),
])
memory = '\n'.join(cut(virtual, start) for start in (
    'static NTSTATUS read_own_memory(', 'NTSTATUS WINAPI NtReadVirtualMemory(',
    'NTSTATUS WINAPI NtWriteVirtualMemory('))
defines = '\n'.join(line for line in server.splitlines()
                    if line.startswith(('#define HORIZON_PROCESS_', '#define HORIZON_CURRENT_PROCESS_HANDLE ')))

fixture = r'''
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define __SWITCH__
#define WINAPI
#define HORIZON_STATUS_SUCCESS 0
#define HORIZON_STATUS_PENDING 0x103u
#define HORIZON_STATUS_INVALID_HANDLE 0xc0000008u
#define HORIZON_STATUS_ACCESS_DENIED 0xc0000022u
#define HORIZON_STATUS_OBJECT_TYPE_MISMATCH 0xc0000024u
#define STATUS_SUCCESS 0
#define STATUS_PARTIAL_COPY 0x8000000du
#define STATUS_ACCESS_VIOLATION 0xc0000005u
typedef unsigned int NTSTATUS;
typedef void *HANDLE;
typedef size_t SIZE_T;
enum { HORIZON_SERVER_OBJECT_EVENT, HORIZON_SERVER_OBJECT_PROCESS };
struct horizon_server_request_header { int req; unsigned int request_size, reply_size; };
struct horizon_server_reply_header { unsigned int error, reply_size; };
struct horizon_server_connection { int reply_fd; unsigned int pid; };
struct horizon_server_object { int type; };
struct horizon_server_handle_entry { struct horizon_server_object *object; unsigned int handle, access; };

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static unsigned short horizon_process_machine = 0x14c;
static unsigned long long horizon_process_peb = 0x7ffd0000;
static long long horizon_process_start_time = 1234;
static struct horizon_server_object process = { HORIZON_SERVER_OBJECT_PROCESS }, event = { HORIZON_SERVER_OBJECT_EVENT };
static struct horizon_server_handle_entry entries[] =
{
    { &process, 4, 0 }, { &process, 8, 0 }, { &process, 12, 0 }, { &event, 16, 0x1fffff },
};
static unsigned char answer[256];

static struct horizon_server_handle_entry *horizon_server_find_handle_locked( unsigned int handle )
{
    for (unsigned int i = 0; i < sizeof(entries) / sizeof(*entries); i++)
        if (entries[i].handle == handle) return &entries[i];
    return NULL;
}
static uintptr_t horizon_get_system_affinity_mask( void ) { return 7; }
static int horizon_server_write_reply( int fd, const void *reply, size_t size, const void *data, size_t data_size )
{
    (void)fd; (void)data;
    assert( size <= sizeof(answer) && !data_size );
    memcpy( answer, reply, size );
    return 0;
}
static int horizon_server_write_status( int fd, unsigned int status )
{
    struct horizon_server_reply_header reply = { status, 0 };
    return horizon_server_write_reply( fd, &reply, sizeof(reply), NULL, 0 );
}
'''

client = r'''
/* The client's side: a fault is a null address here. */
enum { REQ_read_process_memory, REQ_write_process_memory };
static unsigned int server_calls;
static HANDLE GetCurrentProcess( void ) { return (HANDLE)(intptr_t)-1; }
static unsigned int wine_server_obj_handle( HANDLE handle ) { return (unsigned int)(uintptr_t)handle; }
static int virtual_check_buffer_for_write( void *buffer, SIZE_T size ) { (void)size; return buffer != NULL; }
static int virtual_check_buffer_for_read( const void *buffer, SIZE_T size ) { (void)size; return buffer != NULL; }
static NTSTATUS virtual_uninterrupted_write_memory( void *addr, const void *buffer, SIZE_T size )
{
    if (!addr) return STATUS_ACCESS_VIOLATION;
    memcpy( addr, buffer, size );
    return STATUS_SUCCESS;
}
static unsigned int call( int req, unsigned int handle )
{
    struct horizon_server_connection connection = { 0, 1 };
    struct horizon_process_handle_request request = { .handle = handle };

    server_calls++;
    horizon_server_handle_process_memory( &connection, (const void *)&request,
                                          req == REQ_read_process_memory ? HORIZON_PROCESS_VM_READ
                                                                         : HORIZON_PROCESS_VM_WRITE );
    return ((const struct horizon_server_reply_header *)answer)->error;
}
#define SERVER_START_REQ(name) do { struct { int name; unsigned int handle; } message = { REQ_##name, 0 }, *req = &message;
#define SERVER_END_REQ } while (0)
#define wine_server_call(req) call( *(int *)(req), (req)->handle )
#define __TRY if (addr) {
#define __EXCEPT } else {
#define __ENDTRY }
'''

tests = r'''
static const struct horizon_get_process_info_reply *info( unsigned int handle )
{
    struct horizon_server_connection connection = { 0, 1 };
    struct horizon_process_handle_request request = { .handle = handle };

    horizon_server_handle_get_process_info( &connection, (const void *)&request );
    return (const void *)answer;
}

int main(void)
{
    HANDLE all = (HANDLE)4, query = (HANDLE)8, reader = (HANDLE)12;
    char text[8] = "process", copy[8] = "";
    SIZE_T done = 99;

    entries[0].access = horizon_process_map_access( 0x02000000 ); /* MAXIMUM_ALLOWED */
    entries[1].access = horizon_process_map_access( 0x0400 );     /* PROCESS_QUERY_INFORMATION */
    entries[2].access = horizon_process_map_access( 0x0410 );     /* what a module snapshot asks */

    assert( !info( 4 )->header.error && !info( 8 )->header.error && !info( 12 )->header.error );
    assert( !info( 0xffffffff )->header.error );
    assert( info( 4 )->pid == 1 && info( 4 )->peb == 0x7ffd0000 && info( 4 )->machine == 0x14c );
    assert( info( 4 )->start_time == 1234 && !info( 4 )->end_time && info( 4 )->exit_code == 0x103 );
    assert( info( 4 )->priority == 2 && info( 4 )->base_priority == 8 && info( 4 )->affinity == 7 );
    assert( info( 16 )->header.error == HORIZON_STATUS_OBJECT_TYPE_MISMATCH && !info( 16 )->pid );
    assert( info( 20 )->header.error == HORIZON_STATUS_INVALID_HANDLE );

    assert( !NtReadVirtualMemory( GetCurrentProcess(), text, copy, sizeof(copy), &done ) && done == 8 );
    assert( !strcmp( copy, text ) && !server_calls );
    memset( copy, 0, sizeof(copy) );
    assert( !NtReadVirtualMemory( reader, text, copy, sizeof(copy), &done ) && done == 8 );
    assert( !strcmp( copy, text ) && server_calls == 1 );
    assert( NtReadVirtualMemory( reader, NULL, copy, sizeof(copy), &done ) == STATUS_PARTIAL_COPY && !done );
    assert( NtReadVirtualMemory( reader, text, NULL, sizeof(copy), &done ) == STATUS_ACCESS_VIOLATION && !done );
    assert( NtReadVirtualMemory( query, text, copy, 1, &done ) == HORIZON_STATUS_ACCESS_DENIED && !done );
    assert( NtReadVirtualMemory( (HANDLE)16, text, copy, 1, &done ) == HORIZON_STATUS_OBJECT_TYPE_MISMATCH );
    assert( NtReadVirtualMemory( (HANDLE)20, text, copy, 1, NULL ) == HORIZON_STATUS_INVALID_HANDLE );

    assert( !NtWriteVirtualMemory( all, copy, "written", 8, &done ) && done == 8 && !strcmp( copy, "written" ) );
    assert( NtWriteVirtualMemory( reader, copy, "refused", 8, &done ) == HORIZON_STATUS_ACCESS_DENIED && !done );
    assert( !strcmp( copy, "written" ) );
    assert( NtWriteVirtualMemory( all, NULL, "nowhere", 8, &done ) == STATUS_ACCESS_VIOLATION && !done );
    puts( "process handles: information, rights, reads and writes passed" );
    return 0;
}
'''

with tempfile.TemporaryDirectory(prefix='horizon-wine-process-') as tmp:
    source, binary = Path(tmp) / 'test.c', Path(tmp) / 'test'
    source.write_text(fixture + defines + '\n' + code + client + memory + tests)
    subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                    str(source), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
