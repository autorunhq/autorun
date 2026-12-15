#!/usr/bin/env python3
"""Run the in-process server's window hooks (dlls/ntdll/unix/horizon.c): who
they run for and in which order, and that one removed while its chain runs
stays until the chain ends."""
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
source = (root / 'dlls/ntdll/unix/horizon.c').read_text()


def cut(start, end):
    first = source.index(start)
    return source[first:source.index(end, first)]


hooks = cut('#define HORIZON_NTUSER_OBJ_HOOK', 'static struct horizon_user_window *horizon_server_find_window_locked(')
# Low-level hooks go through the message queues, which are not here.
first = hooks.index('static unsigned int horizon_server_hook_ll_pending_locked(')
hooks = hooks[:first] + hooks[hooks.index('static void horizon_server_publish_hooks_locked(', first):]
first = hooks.index('static void horizon_server_publish_hooks_locked(')
hooks = hooks[:first] + hooks[hooks.index('static void horizon_window_hook_free_locked(', first):]

fixture = r'''
#include <assert.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define HORIZON_STATUS_SUCCESS 0
#define HORIZON_STATUS_NOT_IMPLEMENTED 0xc0000002u
#define HORIZON_STATUS_INVALID_HANDLE 0xc0000008u
#define HORIZON_STATUS_INVALID_PARAMETER 0xc000000du
#define HORIZON_STATUS_NO_MEMORY 0xc0000017u
enum { HORIZON_REQ_SET_HOOK, HORIZON_REQ_REMOVE_HOOK, HORIZON_REQ_START_HOOK_CHAIN,
       HORIZON_REQ_FINISH_HOOK_CHAIN, HORIZON_REQ_GET_HOOK_INFO };
#define horizon_trace(...) ((void)0)
struct horizon_server_request_header { int req; unsigned int request_size, reply_size; };
struct horizon_server_reply_header { unsigned int error, reply_size; };
struct horizon_obj_locator { unsigned long long id, offset; };
struct horizon_server_connection { int reply_fd; unsigned int pid, tid; };

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static unsigned int handles, freed, published;
static unsigned char answer[1024];
static unsigned int answer_data;

static unsigned int horizon_server_alloc_user_handle_locked( int type, struct horizon_obj_locator locator,
                                                             unsigned int pid, unsigned int tid, unsigned int *handle )
{
    (void)type; (void)locator; (void)pid; (void)tid;
    *handle = 0x10020 + 2 * handles++;
    return HORIZON_STATUS_SUCCESS;
}
static void horizon_server_free_hook_handle_locked( unsigned int handle ) { (void)handle; freed++; }
static void horizon_server_publish_all_hooks_locked( void ) { published++; }
static int horizon_server_write_reply( int fd, const void *reply, size_t size, const void *data, size_t data_size )
{
    (void)fd;
    memcpy( answer, reply, size );
    if (data_size) memcpy( answer + size, data, data_size );
    answer_data = data_size;
    return 0;
}
static void horizon_server_remove_thread_hooks_locked( unsigned int tid );
'''

tests = r'''
static unsigned int set( unsigned int owner, int id, unsigned int tid, unsigned long long proc, const char *module )
{
    struct horizon_server_connection connection = { 0, 1, owner };
    struct horizon_set_hook_request request = { .id = id, .tid = tid, .proc = proc, .unicode = 1 };
    const struct horizon_set_hook_reply *reply = (const void *)answer;

    horizon_server_handle_window_hook( &connection, (const void *)&request, HORIZON_REQ_SET_HOOK,
                                       (const void *)module, module ? strlen( module ) : 0 );
    return reply->header.error ? 0 : reply->handle;
}
static unsigned int drop( unsigned int tid, unsigned int handle, unsigned long long proc, int id )
{
    struct horizon_server_connection connection = { 0, 1, tid };
    struct horizon_remove_hook_request request = { .handle = handle, .proc = proc, .id = id };

    horizon_server_handle_window_hook( &connection, (const void *)&request, HORIZON_REQ_REMOVE_HOOK, NULL, 0 );
    return ((const struct horizon_server_reply_header *)answer)->error;
}
static const struct horizon_start_hook_chain_reply *start( unsigned int tid, int id )
{
    struct horizon_server_connection connection = { 0, 1, tid };
    struct horizon_start_hook_chain_request request = { .header.reply_size = 520, .id = id };

    horizon_server_handle_window_hook( &connection, (const void *)&request, HORIZON_REQ_START_HOOK_CHAIN, NULL, 0 );
    return (const void *)answer;
}
static unsigned int finish( unsigned int tid, int id )
{
    struct horizon_server_connection connection = { 0, 1, tid };
    struct horizon_finish_hook_chain_request request = { .id = id };

    horizon_server_handle_window_hook( &connection, (const void *)&request, HORIZON_REQ_FINISH_HOOK_CHAIN, NULL, 0 );
    return ((const struct horizon_server_reply_header *)answer)->error;
}
static const struct horizon_get_hook_info_reply *next( unsigned int tid, unsigned int handle )
{
    struct horizon_server_connection connection = { 0, 1, tid };
    struct horizon_get_hook_info_request request = { .header.reply_size = 520, .handle = handle, .get_next = 1 };

    horizon_server_handle_window_hook( &connection, (const void *)&request, HORIZON_REQ_GET_HOOK_INFO, NULL, 0 );
    return (const void *)answer;
}

int main(void)
{
    enum { KEYBOARD = 2, CBT = 5, MOUSE_LL = 14 };
    unsigned int first, second, everyone, other, low;

    /* nothing to run, and nothing to end */
    assert( !start( 4, CBT )->handle && !start( 4, CBT )->header.error );
    assert( finish( 4, CBT ) == HORIZON_STATUS_INVALID_PARAMETER );

    /* what is refused: no procedure, no such kind, journals and WinEvents, a low-level hook of one thread */
    assert( !set( 4, CBT, 4, 0, NULL ) && !set( 4, -2, 4, 1, NULL ) && !set( 4, 16, 4, 1, NULL ) );
    assert( !set( 4, 0, 4, 1, NULL ) && !set( 4, 1, 0, 1, NULL ) && !set( 4, 15, 0, 1, NULL ) );
    assert( !set( 4, MOUSE_LL, 4, 1, NULL ) );
    assert( !horizon_window_hooks && !published );

    /* the last one set runs first, a thread's own before everyone's */
    everyone = set( 4, CBT, 0, 0x300, "hook.dll" );
    first = set( 4, CBT, 4, 0x100, NULL );
    second = set( 4, CBT, 4, 0x200, NULL );
    other = set( 8, CBT, 8, 0x400, NULL );
    assert( everyone && first && second && other && published == 4 );
    assert( start( 4, CBT )->handle == second && start( 4, CBT )->proc == 0x200 && start( 4, CBT )->unicode == 1 );
    assert( !start( 4, CBT )->tid ); /* run by the thread itself */
    assert( next( 4, second )->handle == first && next( 4, first )->handle == everyone );
    assert( next( 4, first )->id == CBT && next( 4, first )->proc == 0x300 );
    assert( answer_data == 8 && !memcmp( answer + sizeof(struct horizon_get_hook_info_reply), "hook.dll", 8 ) );
    assert( !next( 4, everyone )->handle && !next( 4, everyone )->header.error );
    assert( start( 8, CBT )->handle == other && next( 8, other )->handle == everyone );
    assert( start( 12, CBT )->handle == everyone && !start( 12, KEYBOARD )->handle );
    assert( next( 8, first )->header.error == HORIZON_STATUS_INVALID_HANDLE ); /* another thread's */
    while (!finish( 4, CBT )) {}
    assert( !horizon_window_hook_chains[CBT + 1] );

    /* one removed while the chain runs is skipped, and gone when it ends */
    assert( start( 4, CBT )->handle == second );
    assert( !drop( 4, second, 0, 0 ) && !freed );
    assert( drop( 4, second, 0, 0 ) == HORIZON_STATUS_INVALID_HANDLE );
    assert( next( 4, second )->handle == first );
    assert( !finish( 4, CBT ) && freed == 1 );
    assert( next( 4, second )->header.error == HORIZON_STATUS_INVALID_HANDLE );

    /* by procedure, only the thread's own */
    assert( drop( 8, 0, 0x100, CBT ) == HORIZON_STATUS_INVALID_PARAMETER );
    assert( !drop( 4, 0, 0x100, CBT ) && freed == 2 );

    /* the thread that set a low-level hook runs it for the others */
    low = set( 8, MOUSE_LL, 0, 0x500, NULL );
    assert( low && start( 4, MOUSE_LL )->tid == 8 && start( 4, MOUSE_LL )->pid == 1 );
    assert( start( 8, MOUSE_LL )->handle == low && !start( 8, MOUSE_LL )->tid );
    while (!finish( 4, MOUSE_LL )) {}

    /* a thread's hooks end with it */
    horizon_server_remove_thread_hooks_locked( 8 );
    assert( freed == 4 && !start( 8, MOUSE_LL )->handle );
    horizon_server_remove_thread_hooks_locked( 4 );
    assert( freed == 5 && !horizon_window_hooks );
    puts( "window hooks: order, threads, removal and low-level owners passed" );
    return 0;
}
'''

with tempfile.TemporaryDirectory(prefix='horizon-wine-hooks-') as tmp:
    code, binary = Path(tmp) / 'test.c', Path(tmp) / 'test'
    code.write_text(fixture + hooks + tests)
    subprocess.run(['cc', '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-pthread',
                    '-fsanitize=address,undefined', str(code), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)
