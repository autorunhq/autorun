#!/usr/bin/env python3
"""Suspend, change, resume and end a running thread through its state word
(dlls/ntdll/unix/horizon_threads.h): a held thread does not run the program's
code, its registers are those of the call it is in, and no request is missed."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
program = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <linux/futex.h>
#include <limits.h>
#include <stdio.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
#include "horizon_threads.h"

static int futex_wait( const int *addr, int value, long long ns )
{
    struct timespec timeout = { ns / 1000000000, ns % 1000000000 };
    return syscall( SYS_futex, addr, FUTEX_WAIT_PRIVATE, value, ns < 0 ? NULL : &timeout, NULL, 0 );
}
static void futex_wake( const int *addr, int count )
{
    syscall( SYS_futex, addr, FUTEX_WAKE_PRIVATE, count < 0 ? INT_MAX : count, NULL, NULL, 0 );
}
static void nap( long ns )
{
    struct timespec time = { 0, ns };
    nanosleep( &time, NULL );
}

static struct horizon_stop_state stop;
static unsigned int program_steps;  /* what the program does between its calls */
static unsigned int calls_skipped, calls_changed, last_given;
static int ended;

/* The registers of a call, and those SetThreadContext gives. */
struct registers { unsigned int steps; };

static void go_on_with( const struct registers *changed )
{
    if (!changed) return;
    /* each is taken once, in the order given */
    assert( changed->steps == last_given + 1 );
    last_given = changed->steps;
    calls_changed++;
}

static void *program( void *arg )
{
    (void)arg;
    for (unsigned int call = 0;; call++)
    {
        struct registers frame = { __atomic_add_fetch( &program_steps, 1, __ATOMIC_SEQ_CST ) };

        if (horizon_stop_enter( &stop, &frame, futex_wait ))
        {
            calls_skipped++;
            go_on_with( horizon_stop_leave( &stop, futex_wait ) );
            continue;
        }
        if (!(call % 97)) nap( 20000 );  /* a call that takes a while */
        if (!(call % 31))                /* one that sleeps until something is asked of it */
            futex_wait( &stop.word, __atomic_load_n( &stop.word, __ATOMIC_SEQ_CST ), 50000 );
        go_on_with( horizon_stop_leave( &stop, futex_wait ) );
        if (__atomic_load_n( &stop.word, __ATOMIC_SEQ_CST ) & HORIZON_STOP_END) break;
        for (volatile int i = 0; i < (int)(call % 61); i++) {}
    }
    __atomic_store_n( &ended, 1, __ATOMIC_SEQ_CST );
    return NULL;
}

int main( void )
{
    static struct registers given[20001];
    const void *frame;
    unsigned int steps, given_count = 0;
    int changed, pending = 0;
    pthread_t thread;

    /* nobody asks anything: nothing is held, and nothing waits */
    assert( !horizon_stop_hold( &stop, &frame, &changed ) );
    assert( !horizon_stop_enter( &stop, &stop, futex_wait ) && stop.word == HORIZON_STOP_KERNEL && stop.frame == &stop );
    assert( !horizon_stop_hold( &stop, &frame, &changed ) );
    assert( !horizon_stop_leave( &stop, futex_wait ) && !stop.word && !stop.frame );

    assert( !pthread_create( &thread, NULL, program, NULL ) );
    for (unsigned int i = 0; i < ROUNDS; i++)
    {
        horizon_stop_request( &stop, HORIZON_STOP_SUSPEND, 0, 0, futex_wake );
        for (unsigned int tries = 0; !horizon_stop_hold( &stop, &frame, &changed ); tries++)
        {
            assert( tries < 1000000 );
            if (tries > 1000) nap( 1000 );
        }
        /* held in the call after its last step; asked again, it is the same one */
        steps = ((const struct registers *)frame)->steps;
        assert( steps == __atomic_load_n( &program_steps, __ATOMIC_SEQ_CST ) );
        assert( changed <= pending );  /* given last time and not taken yet, or taken */
        if (!(i % 16)) nap( 30000 );
        assert( steps == __atomic_load_n( &program_steps, __ATOMIC_SEQ_CST ) );
        assert( horizon_stop_hold( &stop, &frame, &changed ) && ((const struct registers *)frame)->steps == steps );
        if (!changed) pending = 0;

        horizon_stop_request( &stop, 0, HORIZON_STOP_SUSPEND, 0, futex_wake );
        if (!changed && !(i % 3))
        {
            given[given_count].steps = given_count + 1;
            horizon_stop_release( &stop, &given[given_count++], futex_wake );
            pending = 1;
        }
        else horizon_stop_release( &stop, NULL, futex_wake );
        if (!(i % 5)) nap( 1000 );
    }

    /* ended while it is held: it goes on to its end, and nothing holds it any more */
    horizon_stop_request( &stop, HORIZON_STOP_SUSPEND, 0, 0, futex_wake );
    while (!horizon_stop_hold( &stop, &frame, &changed )) nap( 1000 );
    horizon_stop_request( &stop, HORIZON_STOP_END, 0, 42, futex_wake );
    pthread_join( thread, NULL );
    assert( ended && stop.exit_code == 42 && !horizon_stop_hold( &stop, &frame, &changed ) );
    assert( calls_changed == given_count && last_given == given_count );
    assert( calls_skipped > 0 && calls_skipped < program_steps );
    printf( "thread stop: %d suspensions, %u of them with other registers (%u before a call), and the end passed\n",
            ROUNDS, given_count, calls_skipped );
    return 0;
}
'''
with tempfile.TemporaryDirectory(prefix='horizon-wine-stop-') as tmp:
    source = Path(tmp) / 'test.c'
    source.write_text(program)
    for sanitizer, rounds in (('address,undefined', 20000), ('thread', 4000)):
        binary = Path(tmp) / sanitizer[:4]
        subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
                        '-Wno-unused-function', '-pthread', f'-fsanitize={sanitizer}', f'-DROUNDS={rounds}',
                        '-I', str(root / 'dlls/ntdll/unix'), str(source), '-o', str(binary)], check=True)
        subprocess.run([str(binary)], check=True, timeout=120)
