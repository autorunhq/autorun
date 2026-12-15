#!/usr/bin/env python3
"""Run the in-process server's pool (dlls/ntdll/unix/horizon.c) with real
threads and the real request pipes: that a client's requests stay in order, that
slow and waiting requests hold nobody else up, what happens at the thread limit,
and that every client and every extra worker is let go."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
source = (root / 'dlls/ntdll/unix/horizon.c').read_text()


def cut(start, end='\n}\n'):
    first = source.index(start)
    return source[first:source.index(end, first) + len(end)]


pipes = '\n'.join([
    cut('#define HORIZON_PIPE_BUFFER_SIZE', '\n'),
    cut('struct horizon_pipe\n', '\n};\n'), cut('struct horizon_pipe_file\n', '\n};\n'),
    'static void horizon_server_pool_call( int wanted );',
    cut('static void horizon_pipe_destroy('), cut('static void horizon_pipe_release('),
    cut('static int horizon_pipe_close_r( struct _reent *r, void *fdptr )\n{'),
    cut('static ssize_t horizon_pipe_write_r( struct _reent *r, void *fdptr, const char *ptr, size_t len )\n{'),
])
pool = '\n'.join([
    cut('#define HORIZON_SERVER_POOL_KEEP', '.cond = PTHREAD_COND_INITIALIZER };\n'),
    cut('static __thread int horizon_server_pool_worker;', 'static void horizon_server_sleep_locked( long long timeout )\n'),
    cut('{\n    if (horizon_server_pool_worker && horizon_server_pool_blocking_locked()) return;'),
])
workers = cut('static int horizon_server_pool_want_worker_locked(', 'unsigned int horizon_server_protocol_version(void)\n{')
workers = workers[:workers.rindex('unsigned int horizon_server_protocol_version')]

fixture = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>
#define min(a,b) ((a) < (b) ? (a) : (b))

typedef unsigned long long u64;
static struct { int pipes; } horizon_lifecycle;
struct _reent { int _errno; };
static void horizon_set_reent_errno( struct _reent *r, int error ) { r->_errno = error; }
static void wait_ms( pthread_cond_t *cond, pthread_mutex_t *mutex, unsigned int ms )
{
    struct timespec end;

    clock_gettime( CLOCK_REALTIME, &end );
    end.tv_nsec += ms * 1000000ll;
    end.tv_sec += end.tv_nsec / 1000000000;
    end.tv_nsec %= 1000000000;
    pthread_cond_timedwait( cond, mutex, &end );
}
/* the runtime's takes 250 ms */
static void horizon_cond_wait_quit( pthread_cond_t *cond, pthread_mutex_t *mutex ) { wait_ms( cond, mutex, 5 ); }

/* A kernel that can be at its thread limit, and counts what runs. */
static int full, live, most, refused;
static void *(*pool_entry)( void * );
static void *counted_entry( void *arg )
{
    void *ret = pool_entry( arg );
    __atomic_sub_fetch( &live, 1, __ATOMIC_SEQ_CST );
    return ret;
}
static int create( pthread_t *thread, void *(*entry)( void * ) )
{
    int now, seen;

    if (__atomic_load_n( &full, __ATOMIC_SEQ_CST ))
    {
        __atomic_add_fetch( &refused, 1, __ATOMIC_SEQ_CST );
        return EAGAIN;
    }
    pool_entry = entry;
    now = __atomic_add_fetch( &live, 1, __ATOMIC_SEQ_CST );
    for (seen = __atomic_load_n( &most, __ATOMIC_SEQ_CST ); seen < now;)
        if (__atomic_compare_exchange_n( &most, &seen, now, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST )) break;
    return pthread_create( thread, NULL, counted_entry, NULL );
}
'''

server = r'''
#define HORIZON_SERVER_THREAD_PRIORITY 0x39
#define CUR_THREAD_HANDLE 0
#define svcSetThreadPriority( handle, priority ) ((void)(handle), (void)(priority))
static void (*wine_nx_thread_register)( int kind, unsigned int tid, void *teb );

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t horizon_server_objects_cond = PTHREAD_COND_INITIALIZER;

/* What a client asks for, and how it is answered. */
enum { NOTHING, SLOW, WAIT, LET_GO, BIG };
struct request { int what; unsigned int number, size; };
struct horizon_server_connection
{
    int request_fd;
    struct horizon_pipe *request_pipe;
    struct horizon_server_connection *pool_next;
    int pooled, pool_queued;
    struct horizon_pipe_file *reader, *writer;
    unsigned int next_number, answered;
    int serving;
    pthread_mutex_t mutex;
    pthread_cond_t cond;
};
static __thread struct horizon_server_connection *horizon_server_current;
static struct horizon_server_connection *adding;
static struct horizon_pipe *horizon_pipe_from_fd( int fd ) { assert( fd == 7 ); return adding->writer->pipe; }
static void horizon_server_thread_ended( void ) { pthread_detach( pthread_self() ); }
static int let_go, waiting, finished;
'''

sleep_stub = r'''
/* condvarWaitTimeout, of which the pool's workers may be asked to do only so much */
#define condvarWaitTimeout( cond, mutex, ns ) wait_ms( &horizon_server_objects_cond, &horizon_server_objects_mutex, 20 )
#define HORIZON_SERVER_WAIT_SLICE 200000LL
static unsigned int horizon_server_sleepers;
'''

serving = r'''
static int read_pipe( struct horizon_pipe *pipe, void *data, size_t size )
{
    char *out = data;

    pthread_mutex_lock( &pipe->mutex );
    while (size)
    {
        size_t chunk;

        while (!pipe->used && pipe->write_open)
        {
            pipe->read_waiters++;
            horizon_cond_wait_quit( &pipe->can_read, &pipe->mutex );
            pipe->read_waiters--;
        }
        if (!pipe->used) break;
        chunk = min( size, min( pipe->used, HORIZON_PIPE_BUFFER_SIZE - pipe->head ) );
        memcpy( out, pipe->buffer + pipe->head, chunk );
        pipe->head = (pipe->head + chunk) % HORIZON_PIPE_BUFFER_SIZE;
        pipe->used -= chunk;
        if (pipe->write_waiters) pthread_cond_signal( &pipe->can_write );
        out += chunk;
        size -= chunk;
    }
    pthread_mutex_unlock( &pipe->mutex );
    return !size;
}

static int horizon_server_serve_one( struct horizon_server_connection *connection )
{
    struct request request;

    assert( horizon_server_current == connection );
    assert( !__atomic_exchange_n( &connection->serving, 1, __ATOMIC_SEQ_CST ) ); /* one worker at a time */
    if (!read_pipe( connection->request_pipe, &request, sizeof(request) ))
    {
        __atomic_store_n( &connection->serving, 0, __ATOMIC_SEQ_CST );
        return 0;
    }
    assert( request.number == connection->next_number );
    connection->next_number++;
    if (request.what == BIG)
    {
        unsigned char *data = malloc( request.size );

        assert( data && read_pipe( connection->request_pipe, data, request.size ) );
        for (unsigned int i = 0; i < request.size; i++) assert( data[i] == (unsigned char)(i * 7) );
        free( data );
    }
    if (request.what == SLOW) usleep( 150000 );
    if (request.what == WAIT)
    {
        pthread_mutex_lock( &horizon_server_objects_mutex );
        waiting++;
        while (!let_go) horizon_server_sleep_locked( HORIZON_SERVER_WAIT_SLICE );
        waiting--;
        pthread_mutex_unlock( &horizon_server_objects_mutex );
    }
    if (request.what == LET_GO)
    {
        pthread_mutex_lock( &horizon_server_objects_mutex );
        let_go = 1;
        pthread_cond_broadcast( &horizon_server_objects_cond );
        pthread_mutex_unlock( &horizon_server_objects_mutex );
    }
    __atomic_store_n( &connection->serving, 0, __ATOMIC_SEQ_CST );
    pthread_mutex_lock( &connection->mutex );
    connection->answered = request.number + 1;
    pthread_cond_signal( &connection->cond );
    pthread_mutex_unlock( &connection->mutex );
    return 1;
}

static void horizon_server_finish_connection( struct horizon_server_connection *connection )
{
    struct _reent r;

    pthread_mutex_lock( &connection->request_pipe->mutex );
    connection->request_pipe->on_data = NULL;
    pthread_mutex_unlock( &connection->request_pipe->mutex );
    horizon_pipe_close_r( &r, &connection->reader );
    pthread_mutex_destroy( &connection->mutex );
    pthread_cond_destroy( &connection->cond );
    free( connection );
    __atomic_add_fetch( &finished, 1, __ATOMIC_SEQ_CST );
}
'''

tests = r'''
static unsigned long long now_ms( void )
{
    struct timespec now;

    clock_gettime( CLOCK_MONOTONIC, &now );
    return now.tv_sec * 1000ull + now.tv_nsec / 1000000;
}

static struct horizon_server_connection *client( void )
{
    struct horizon_server_connection *connection = calloc( 1, sizeof(*connection) );
    struct horizon_pipe *pipe = calloc( 1, sizeof(*pipe) );

    assert( connection && pipe );
    pthread_mutex_init( &pipe->mutex, NULL );
    pthread_cond_init( &pipe->can_read, NULL );
    pthread_cond_init( &pipe->can_write, NULL );
    pthread_mutex_init( &connection->mutex, NULL );
    pthread_cond_init( &connection->cond, NULL );
    pipe->refs = 2;
    pipe->read_open = pipe->write_open = 1;
    connection->request_fd = 7;
    connection->reader = calloc( 1, sizeof(*connection->reader) );
    connection->writer = calloc( 1, sizeof(*connection->writer) );
    connection->reader->pipe = connection->writer->pipe = pipe;
    connection->writer->write_end = 1;
    return connection;
}
static int add( struct horizon_server_connection *connection )
{
    adding = connection;
    return horizon_server_pool_add( connection );
}
/* The header and the data are written one after the other, as send_request does. */
static void ask( struct horizon_server_connection *connection, int what, unsigned int number, unsigned int size )
{
    struct request request = { what, number, size };
    struct _reent r;

    assert( horizon_pipe_write_r( &r, &connection->writer, (const char *)&request, sizeof(request) ) == sizeof(request) );
    if (size)
    {
        unsigned char *data = malloc( size );

        for (unsigned int i = 0; i < size; i++) data[i] = i * 7;
        assert( horizon_pipe_write_r( &r, &connection->writer, (const char *)data, size ) == (ssize_t)size );
        free( data );
    }
}
static void answer( struct horizon_server_connection *connection, unsigned int number )
{
    pthread_mutex_lock( &connection->mutex );
    while (connection->answered <= number) pthread_cond_wait( &connection->cond, &connection->mutex );
    pthread_mutex_unlock( &connection->mutex );
}
static void leave( struct horizon_server_connection *connection )
{
    struct horizon_pipe_file *writer = connection->writer;
    struct _reent r;

    horizon_pipe_close_r( &r, &writer );
}
static void wait_for( const int *value, int wanted )
{
    for (unsigned int i = 0; __atomic_load_n( value, __ATOMIC_SEQ_CST ) != wanted; i++)
    {
        assert( i < 10000 );
        usleep( 1000 );
    }
}
static void wait_waiting( int wanted )
{
    for (unsigned int i = 0, seen = ~0u; seen != (unsigned int)wanted; i++)
    {
        assert( i < 10000 );
        pthread_mutex_lock( &horizon_server_objects_mutex );
        seen = waiting;
        pthread_mutex_unlock( &horizon_server_objects_mutex );
        usleep( 1000 );
    }
}

static void *busy_client( void *arg )
{
    struct horizon_server_connection *connection = arg;

    for (unsigned int i = 0; i < 1500; i++)
    {
        ask( connection, i % 300 ? NOTHING : BIG, i, i % 300 ? 0 : 3000 );
        if (i % 3) answer( connection, i ); /* not every request has an answer to wait for */
    }
    leave( connection );
    return NULL;
}

int main( void )
{
    struct horizon_server_connection *clients[24];
    pthread_t threads[24];
    unsigned long long start;

    /* no place for a worker: the client is refused, and nothing is left behind */
    clients[0] = client();
    full = 1;
    assert( !add( clients[0] ) && !clients[0]->pooled && !horizon_server_pool.workers && !horizon_server_pool.starting );
    full = 0;

    /* many clients, few workers, every client's requests in order */
    for (unsigned int i = 0; i < 24; i++)
    {
        if (i) clients[i] = client();
        assert( add( clients[i] ) );
        assert( !pthread_create( &threads[i], NULL, busy_client, clients[i] ) );
    }
    for (unsigned int i = 0; i < 24; i++) pthread_join( threads[i], NULL );
    wait_for( &finished, 24 );
    assert( most >= HORIZON_SERVER_POOL_KEEP && most <= HORIZON_SERVER_POOL_RUN );
    wait_for( &live, HORIZON_SERVER_POOL_KEEP ); /* the others leave */

    /* a request bigger than its pipe is read while it is written */
    clients[0] = client();
    assert( add( clients[0] ) );
    ask( clients[0], BIG, 0, 3 * HORIZON_PIPE_BUFFER_SIZE + 5 );
    answer( clients[0], 0 );

    /* requests that take long do not hold up the one after them */
    for (unsigned int i = 1; i < 5; i++) assert( add( clients[i] = client() ) );
    start = now_ms();
    for (unsigned int i = 1; i < 4; i++) ask( clients[i], SLOW, 0, 0 );
    ask( clients[4], NOTHING, 0, 0 );
    answer( clients[4], 0 );
    assert( now_ms() - start < 120 );
    for (unsigned int i = 1; i < 4; i++) answer( clients[i], 0 );

    /* nor do requests that wait for another client, however many */
    most = 0;
    for (unsigned int i = 5; i < 15; i++)
    {
        assert( add( clients[i] = client() ) );
        ask( clients[i], WAIT, 0, 0 );
    }
    wait_waiting( 10 );
    ask( clients[4], NOTHING, 1, 0 );
    answer( clients[4], 1 );
    ask( clients[4], LET_GO, 2, 0 );
    for (unsigned int i = 5; i < 15; i++) answer( clients[i], 0 );
    wait_for( &live, HORIZON_SERVER_POOL_KEEP );
    pthread_mutex_lock( &horizon_server_pool.mutex );
    assert( !horizon_server_pool.blocked && !horizon_server_pool.starting && !horizon_server_pool.queued );
    assert( horizon_server_pool.workers == HORIZON_SERVER_POOL_KEEP );
    pthread_mutex_unlock( &horizon_server_pool.mutex );

    /* at the thread limit with every worker waiting, the next place goes to a worker */
    pthread_mutex_lock( &horizon_server_objects_mutex );
    let_go = 0;
    pthread_mutex_unlock( &horizon_server_objects_mutex );
    __atomic_store_n( &full, 1, __ATOMIC_SEQ_CST );
    for (unsigned int i = 5; i < 5 + HORIZON_SERVER_POOL_KEEP; i++) ask( clients[i], WAIT, 1, 0 );
    wait_waiting( HORIZON_SERVER_POOL_KEEP );
    refused = 0;
    ask( clients[4], LET_GO, 3, 0 );
    usleep( 100000 );
    assert( clients[4]->next_number == 3 );
    assert( __atomic_load_n( &refused, __ATOMIC_SEQ_CST ) > 1 && __atomic_load_n( &refused, __ATOMIC_SEQ_CST ) < 40 );
    __atomic_store_n( &full, 0, __ATOMIC_SEQ_CST );
    answer( clients[4], 3 );
    for (unsigned int i = 5; i < 5 + HORIZON_SERVER_POOL_KEEP; i++) answer( clients[i], 1 );

    for (unsigned int i = 0; i < 15; i++) leave( clients[i] );
    wait_for( &finished, 24 + 15 );
    wait_for( &live, HORIZON_SERVER_POOL_KEEP );
    puts( "server pool: order, slow and waiting requests, the thread limit and leaving clients passed" );
    return 0;
}
'''

program = (fixture + pipes + server + sleep_stub + pool +
           '#define pthread_create( thread, attr, entry, arg ) create( thread, entry )\n' +
           serving + 'static int horizon_server_pool_want_worker_locked( void );\n' + workers +
           '#undef pthread_create\n' + tests)
with tempfile.TemporaryDirectory(prefix='horizon-wine-pool-') as tmp:
    code = Path(tmp) / 'test.c'
    code.write_text(program)
    for sanitizer in ('address,undefined', 'thread'):
        binary = Path(tmp) / sanitizer[:4]
        subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wno-unused-variable',
                        '-pthread', f'-fsanitize={sanitizer}', str(code), '-o', str(binary)], check=True)
        subprocess.run([str(binary)], check=True, timeout=120)
