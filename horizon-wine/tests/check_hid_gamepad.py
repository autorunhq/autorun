#!/usr/bin/env python3
"""The controller as a HID device (horizon-wine/source/hid_gamepad.c), opened,
asked and read through the in-process server's own functions (horizon.c), with
the reports read back by Wine's hid.dll code as a program would: what each
button, stick and trigger shows as, and how a read that waits ends -- when the
pad changes, when it is cancelled and when the file is closed."""
from pathlib import Path
import os
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
source = (root / 'dlls/ntdll/unix/horizon.c').read_text(errors='surrogateescape')


def definition(name):
    for match in re.finditer(r'^(?:static )?[^;{\n]*?\b' + name + r'\(', source, re.M):
        brace = source.index('{', match.end())
        if ';' in source[match.end():brace]:
            continue
        end, depth = brace + 1, 1
        while depth:
            depth += (source[end] == '{') - (source[end] == '}')
            end += 1
        return source[match.start():end]
    raise SystemExit(f'{name} not found')


def struct(name):
    start = source.index(f'struct {name}\n{{')
    return source[start:source.index('};', start) + 2]


defines = '\n'.join(line for line in source.splitlines()
                    if re.match(r'#define HORIZON_(STATUS_\w+ |APC_|ASYNC_STALE|NT_ERROR)', line))
functions = '\n\n'.join(definition(name) for name in (
    'horizon_server_async_create_locked', 'horizon_server_async_free_locked', 'horizon_async_finish_locked',
    'horizon_server_async_result_locked', 'horizon_server_async_apc_locked', 'horizon_server_ioctl_start',
    'horizon_server_ioctl_done', 'horizon_sock_poll_all_asyncs_locked', 'horizon_server_handle_get_async_result',
    'horizon_server_open_device', 'wine_nx_device_reports', 'horizon_server_handle_device_read',
    'horizon_server_handle_device_write', 'horizon_server_is_device', 'horizon_server_handle_device_ioctl'))

# Where the rest of the server meets devices.
assert 'object->type == HORIZON_SERVER_OBJECT_DEVICE' in definition('horizon_server_close_object_handle')
assert 'wine_nx_hid_close( object->device_file )' in definition('horizon_server_free_object')
assert 'HORIZON_SERVER_OBJECT_DEVICE' in definition('horizon_server_handle_get_handle_fd')
ioctl = definition('horizon_server_handle_ioctl')
assert ioctl.index('horizon_server_handle_device_ioctl') < ioctl.index('horizon_server_handle_nsi_ioctl')

fixture = r'''
#include <assert.h>
#include <pthread.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ntstatus.h"
#define WIN32_NO_STATUS
#include "windef.h"
#include "winbase.h"
#include "winternl.h"
#include "winioctl.h"
#include "hidusage.h"
#include "ddk/hidclass.h"
#include "ddk/hidpi.h"
#include "xinput.h"
#include "wine/debug.h"
#include "hid_gamepad.h"

@DEFINES@
#define HORIZON_FILE_SKIP_COMPLETION_PORT_ON_SUCCESS 0x1

struct horizon_server_request_header { int req; unsigned int request_size; unsigned int reply_size; };
struct horizon_server_reply_header { unsigned int error; unsigned int reply_size; };
@STRUCTS@

enum { HORIZON_SERVER_OBJECT_EVENT = 1, HORIZON_SERVER_OBJECT_DEVICE };

struct horizon_server_object
{
    int type, refs, signaled, file_fd;
    unsigned int file_access, file_options;
    void *device_file;
    struct horizon_server_object *file_completion;
    unsigned long long file_completion_key;
    unsigned int file_completion_flags;
    struct { unsigned int tid; } thread;
    struct horizon_server_object *thread_next;
};
struct horizon_server_handle_entry { unsigned int handle; struct horizon_server_object *object; };
struct horizon_server_connection { unsigned int tid; int reply_fd; };

static pthread_mutex_t horizon_server_objects_mutex = PTHREAD_MUTEX_INITIALIZER;
static struct horizon_async_list horizon_asyncs;
static unsigned int horizon_async_apc_ids;
static struct horizon_server_object *horizon_server_threads;
static struct horizon_server_object objects[16];
static struct horizon_server_handle_entry entries[16];
static unsigned int next_handle = 1;
static unsigned long long fake_now = 1000000;
static int async_wakes, object_wakes, sock_polls;
static struct { unsigned int error, reply_size, size; unsigned char data[4096]; unsigned int data_size; } answer;

static unsigned long long horizon_async_now(void) { return fake_now; }
static void horizon_report_async( const char *what, const struct horizon_async *async, unsigned int status ) {}
static void horizon_sync_notify_async_locked(void) { async_wakes++; }
static void horizon_sync_notify_object_locked( struct horizon_server_object *object, int satisfy ) { object_wakes++; }
static void horizon_server_free_object( struct horizon_server_object *object ) { assert( 0 ); }
static void horizon_server_post_completion_locked( struct horizon_server_object *port, unsigned long long key,
                                                   unsigned long long value, unsigned int status,
                                                   unsigned long long info ) { assert( 0 ); }
static unsigned int horizon_server_queue_user_apc_locked( struct horizon_server_object *thread, const unsigned char *call,
                                                          unsigned int size ) { assert( 0 ); return 0; }
static int horizon_sock_poll_asyncs_locked( unsigned int handle, struct horizon_server_object *object )
{
    sock_polls++;
    return 0;
}

static int horizon_server_write_reply( int fd, const void *reply, unsigned int size, const void *data, unsigned int data_size )
{
    memset( &answer, 0, sizeof(answer) );
    answer.error = ((const struct horizon_server_reply_header *)reply)->error;
    answer.reply_size = ((const struct horizon_server_reply_header *)reply)->reply_size;
    if (size == sizeof(struct horizon_device_io_reply)) answer.size = ((const struct horizon_device_io_reply *)reply)->size;
    assert( answer.reply_size == data_size && data_size <= sizeof(answer.data) );
    if (data_size) memcpy( answer.data, data, data_size );
    answer.data_size = data_size;
    return 0;
}

static int horizon_server_write_status( int fd, unsigned int status )
{
    struct horizon_server_reply_header reply = { status, 0 };
    return horizon_server_write_reply( fd, &reply, sizeof(reply), NULL, 0 );
}

static struct horizon_server_handle_entry *horizon_server_find_handle_locked( unsigned int handle )
{
    return handle && handle < next_handle && entries[handle].object ? &entries[handle] : NULL;
}

static struct horizon_server_handle_entry *horizon_server_create_handle_locked( int type )
{
    unsigned int handle = next_handle++;

    assert( handle < ARRAY_SIZE(entries) );
    entries[handle].handle = handle;
    entries[handle].object = &objects[handle];
    memset( &objects[handle], 0, sizeof(objects[handle]) );
    objects[handle].type = type;
    objects[handle].refs = 1;
    return &entries[handle];
}

static unsigned int horizon_server_find_typed_object_locked( unsigned int handle, int type,
                                                             struct horizon_server_object **object )
{
    struct horizon_server_handle_entry *entry = horizon_server_find_handle_locked( handle );

    *object = NULL;
    if (!entry) return HORIZON_STATUS_INVALID_HANDLE;
    if (entry->object->type != type) return HORIZON_STATUS_OBJECT_TYPE_MISMATCH;
    *object = entry->object;
    return 0;
}

static unsigned int horizon_server_find_io_object_locked( unsigned int handle, struct horizon_server_object **object )
{
    return horizon_server_find_typed_object_locked( handle, HORIZON_SERVER_OBJECT_DEVICE, object );
}

@SIGNAL@
static void horizon_async_finish_locked( struct horizon_async *async, unsigned int status, unsigned long long total );
@FUNCTIONS@

/* The runtime's side. */
static XINPUT_GAMEPAD pad;
static int connected = 1, presented = 1;
int wine_nx_xinput_player( XINPUT_GAMEPAD *gamepad ) { if (connected) *gamepad = pad; return connected; }
int wine_nx_xinput_presented(void) { return presented; }
void wine_nx_runtime_trace( const char *msg ) { puts( msg ); }
unsigned char __cdecl __wine_dbg_get_channel_flags( struct __wine_debug_channel *channel ) { return 0; }
const char * __cdecl __wine_dbg_strdup( const char *str ) { return str; }
INT WINAPI MulDiv( INT a, INT b, INT c ) { return (LONGLONG)a * b / c; }
int __cdecl __wine_dbg_output( const char *str ) { return 0; }
int __cdecl __wine_dbg_header( enum __wine_debug_class cls, struct __wine_debug_channel *channel,
                               const char *function ) { return -1; }

static struct horizon_server_connection owner = { 0x20 };

static unsigned int open_file( const WCHAR *name )
{
    struct horizon_open_file_object_request request = { .access = GENERIC_READ | GENERIC_WRITE };
    unsigned int len = 0, handle = 0;
    void *device;

    while (name[len]) len++;
    if (!(device = wine_nx_hid_open( name, len * sizeof(WCHAR) ))) return 0;
    assert( !horizon_server_open_device( &request, device, &handle ) );
    assert( entries[handle].object->signaled && entries[handle].object->file_fd == -1 );
    assert( horizon_server_is_device( handle ) );
    return handle;
}

static unsigned int device_ioctl( unsigned int handle, unsigned int code, const void *in, unsigned int in_size,
                                  const void *out, unsigned int out_size )
{
    struct horizon_ioctl_request request = { .code = code };
    unsigned char data[2 * 4096];
    unsigned int size = in_size;

    if (in_size) memcpy( data, in, in_size );
    if ((code & 3) != METHOD_BUFFERED)  /* as server_ioctl_file sends it */
    {
        if (out) memcpy( data + in_size, out, out_size );
        else memset( data + in_size, 0xcc, out_size );
        size += out_size;
    }
    request.header.reply_size = out_size;
    request.async.handle = handle;
    horizon_server_handle_device_ioctl( &owner, &request, data, size );
    return answer.error;
}

static unsigned int read_file( unsigned int handle, unsigned int event, unsigned int size, unsigned long long user )
{
    struct horizon_device_io_request request = { .async = { .handle = handle, .event = event, .user = user, .iosb = user } };

    request.header.reply_size = size;
    horizon_server_handle_device_read( &owner, (unsigned char *)&request );
    return answer.error;
}

/* A thread that waits: it is given the async's system APC, takes the data, and
 * says with its next select how it ended. */
static unsigned int run_apc( unsigned int tid, unsigned long long user, unsigned int size )
{
    struct horizon_server_connection thread = { tid };
    struct horizon_get_async_result_request get = { .user_arg = user };
    struct horizon_select_request select = {0};
    unsigned char call[HORIZON_APC_CALL_SIZE], result[HORIZON_APC_RESULT_SIZE] = {0};
    unsigned int status, total = 0;

    if (!(select.prev_apc = horizon_server_async_apc_locked( &thread, call ))) return STATUS_NOT_FOUND;
    assert( !memcmp( call + 8, &user, sizeof(user) ) );
    memcpy( &status, call + 4, sizeof(status) );
    if (status == STATUS_ALERTED)
    {
        get.header.reply_size = size;
        horizon_server_handle_get_async_result( &owner, (unsigned char *)&get );
        status = answer.error;
        total = answer.data_size;
    }
    memcpy( result + 4, &status, sizeof(status) );
    memcpy( result + 8, &total, sizeof(total) );
    horizon_server_async_result_locked( &select, result, sizeof(result) );
    return status;
}

static PHIDP_PREPARSED_DATA preparsed;
static HIDP_CAPS caps;

static LONG value_of( USAGE usage )
{
    ULONG value = 0xdead;
    assert( HidP_GetUsageValue( HidP_Input, HID_USAGE_PAGE_GENERIC, 0, usage, &value, preparsed, (char *)answer.data,
                                caps.InputReportByteLength ) == HIDP_STATUS_SUCCESS );
    return value;
}

static unsigned int buttons_of(void)
{
    USAGE usages[32];
    ULONG count = ARRAY_SIZE(usages), i, mask = 0;
    assert( HidP_GetUsages( HidP_Input, HID_USAGE_PAGE_BUTTON, 0, usages, &count, preparsed, (char *)answer.data,
                            caps.InputReportByteLength ) == HIDP_STATUS_SUCCESS );
    for (i = 0; i < count; i++) mask |= 1 << (usages[i] - 1);
    return mask;
}

static void describe( unsigned int handle )
{
    HID_COLLECTION_INFORMATION info;
    static const WCHAR product[] = HID_GAMEPAD_PRODUCT;

    assert( !device_ioctl( handle, IOCTL_HID_GET_COLLECTION_INFORMATION, NULL, 0, NULL, sizeof(info) ) );
    memcpy( &info, answer.data, sizeof(info) );
    assert( info.VendorID == 0x045e && info.ProductID == 0x028e && info.DescriptorSize );
    assert( device_ioctl( handle, IOCTL_HID_GET_COLLECTION_DESCRIPTOR, NULL, 0, NULL, info.DescriptorSize - 1 ) );
    free( preparsed );
    preparsed = malloc( info.DescriptorSize );
    assert( !device_ioctl( handle, IOCTL_HID_GET_COLLECTION_DESCRIPTOR, NULL, 0, NULL, 4096 ) );
    assert( answer.data_size == info.DescriptorSize );
    memcpy( preparsed, answer.data, info.DescriptorSize );
    assert( HidP_GetCaps( preparsed, &caps ) == HIDP_STATUS_SUCCESS );
    assert( caps.UsagePage == HID_USAGE_PAGE_GENERIC && caps.Usage == HID_USAGE_GENERIC_GAMEPAD );
    assert( !device_ioctl( handle, IOCTL_HID_GET_PRODUCT_STRING, NULL, 0, NULL, 256 ) );
    assert( answer.data_size == sizeof(product) && !memcmp( answer.data, product, sizeof(product) ) );
    assert( device_ioctl( handle, IOCTL_HID_GET_SERIALNUMBER_STRING, NULL, 0, NULL, 256 ) == STATUS_INVALID_PARAMETER );
}

int main(void)
{
    struct horizon_server_object thread = {0};
    unsigned int ig, xi, event_handle, length, i;
    unsigned char request[4096] = {0};
    static const struct { WORD pad; unsigned int ig, xi; } buttons[] =
    {
        { XINPUT_GAMEPAD_A, 0x001, 0x001 }, { XINPUT_GAMEPAD_B, 0x002, 0x002 }, { XINPUT_GAMEPAD_X, 0x004, 0x004 },
        { XINPUT_GAMEPAD_Y, 0x008, 0x008 }, { XINPUT_GAMEPAD_LEFT_SHOULDER, 0x010, 0x010 },
        { XINPUT_GAMEPAD_RIGHT_SHOULDER, 0x020, 0x020 }, { XINPUT_GAMEPAD_BACK, 0x040, 0x040 },
        { XINPUT_GAMEPAD_START, 0x080, 0x080 }, { XINPUT_GAMEPAD_LEFT_THUMB, 0x100, 0x100 },
        { XINPUT_GAMEPAD_RIGHT_THUMB, 0x200, 0x200 },
    };
    static const struct { WORD pad; LONG hat; } hats[] =
    {
        { XINPUT_GAMEPAD_DPAD_UP, 1 }, { XINPUT_GAMEPAD_DPAD_UP | XINPUT_GAMEPAD_DPAD_RIGHT, 2 },
        { XINPUT_GAMEPAD_DPAD_RIGHT, 3 }, { XINPUT_GAMEPAD_DPAD_DOWN | XINPUT_GAMEPAD_DPAD_RIGHT, 4 },
        { XINPUT_GAMEPAD_DPAD_DOWN, 5 }, { XINPUT_GAMEPAD_DPAD_DOWN | XINPUT_GAMEPAD_DPAD_LEFT, 6 },
        { XINPUT_GAMEPAD_DPAD_LEFT, 7 }, { XINPUT_GAMEPAD_DPAD_UP | XINPUT_GAMEPAD_DPAD_LEFT, 8 },
    };

    setvbuf( stdout, NULL, _IOLBF, 0 );
    thread.thread.tid = owner.tid;
    horizon_server_threads = &thread;

    /* Nothing is there for a program whose controls are keys, nor before. */
    assert( !open_file( HID_GAMEPAD_IG_LINK ) );
    presented = 0;
    assert( !wine_nx_hid_gamepad_available() && !open_file( HID_GAMEPAD_IG_LINK ) );
    presented = 1;
    assert( wine_nx_hid_gamepad_available() && !wine_nx_hid_poll() );
    assert( !open_file( u"\\??\\HID#VID_045E&PID_028E&IG_00#0000" ) );
    assert( !open_file( HID_GAMEPAD_IG_LINK u"\\x" ) && !open_file( u"" ) );

    /* SetupAPI gives names in lower case. */
    assert( (ig = open_file( u"\\??\\hid#vid_045e&pid_028e&ig_00#0000#{4d1e55b2-f16f-11cf-88cb-001111000030}" )) );
    describe( ig );
    assert( caps.InputReportByteLength == 15 && caps.NumberInputButtonCaps == 1 && caps.NumberInputValueCaps == 6 );
    length = caps.InputReportByteLength;

    /* The first read has the pad as it is: released, so centred. */
    assert( read_file( ig, 0, length - 1, 1 ) == STATUS_INVALID_BUFFER_SIZE );
    assert( !read_file( ig, 0, length, 1 ) && answer.data_size == length );
    assert( value_of( HID_USAGE_GENERIC_X ) == 0x8000 && value_of( HID_USAGE_GENERIC_Y ) == 0x7fff );
    assert( value_of( HID_USAGE_GENERIC_Z ) == 0x8000 && !buttons_of() );

    /* The next waits, and the socket poller leaves it alone. */
    event_handle = horizon_server_create_handle_locked( HORIZON_SERVER_OBJECT_EVENT )->handle;
    entries[event_handle].object->signaled = 1;
    assert( read_file( ig, event_handle, length, 2 ) == STATUS_PENDING );
    assert( !entries[event_handle].object->signaled && !entries[ig].object->signaled );
    assert( !horizon_sock_poll_all_asyncs_locked() && !sock_polls && !horizon_async_any_queued( &horizon_asyncs ) );
    assert( wine_nx_hid_poll() && !async_wakes && run_apc( owner.tid, 2, length ) == STATUS_NOT_FOUND );

    pad.sThumbLX = 32767; pad.sThumbLY = 32767; pad.sThumbRX = -32768; pad.sThumbRY = -32768;
    pad.bLeftTrigger = 255;
    assert( wine_nx_hid_poll() && async_wakes == 1 );
    assert( !run_apc( owner.tid, 2, length ) && answer.data_size == length );
    assert( entries[event_handle].object->signaled && entries[ig].object->signaled && !horizon_asyncs.head );
    assert( value_of( HID_USAGE_GENERIC_X ) == 0xffff && !value_of( HID_USAGE_GENERIC_Y ) );  /* up is 0 */
    assert( !value_of( HID_USAGE_GENERIC_RX ) && value_of( HID_USAGE_GENERIC_RY ) == 0xffff );
    assert( value_of( HID_USAGE_GENERIC_Z ) == 0x8000 + 255 * 128 );
    pad.bLeftTrigger = 0;
    pad.bRightTrigger = 255;
    assert( wine_nx_hid_poll() && !read_file( ig, 0, length, 3 ) );
    assert( value_of( HID_USAGE_GENERIC_Z ) == 0x8000 - 255 * 128 );  /* the two share an axis */
    memset( &pad, 0, sizeof(pad) );

    /* Both devices at once: Wine's has the triggers apart, and the D-pad on
     * buttons as well. */
    assert( (xi = open_file( HID_GAMEPAD_XI_LINK )) );
    for (i = 0; i < ARRAY_SIZE(buttons); i++)
    {
        pad.wButtons = buttons[i].pad;
        wine_nx_hid_poll();
        describe( ig );
        memset( request, 0, sizeof(request) );
        assert( !device_ioctl( ig, IOCTL_HID_GET_INPUT_REPORT, NULL, 0, request, length ) && buttons_of() == buttons[i].ig );
        describe( xi );
        request[0] = preparsed ? 1 : 0;
        if (device_ioctl( xi, IOCTL_HID_GET_INPUT_REPORT, NULL, 0, request, caps.InputReportByteLength ))
        {
            request[0] = 0;
            assert( !device_ioctl( xi, IOCTL_HID_GET_INPUT_REPORT, NULL, 0, request, caps.InputReportByteLength ) );
        }
        assert( buttons_of() == buttons[i].xi );
    }
    for (i = 0; i < ARRAY_SIZE(hats); i++)
    {
        pad.wButtons = hats[i].pad;
        wine_nx_hid_poll();
        describe( ig );
        memset( request, 0, sizeof(request) );
        assert( !device_ioctl( ig, IOCTL_HID_GET_INPUT_REPORT, NULL, 0, request, length ) );
        assert( value_of( HID_USAGE_GENERIC_HATSWITCH ) == hats[i].hat && !buttons_of() );
    }
    pad.wButtons = 0;
    pad.bLeftTrigger = 255;
    pad.sThumbLY = 32767;
    wine_nx_hid_poll();
    describe( xi );
    while (!read_file( xi, 0, caps.InputReportByteLength, 4 )) memcpy( request, answer.data, answer.data_size );
    run_apc( owner.tid, 4, 0 );  /* nothing: the read is waiting */
    memcpy( answer.data, request, caps.InputReportByteLength );
    assert( value_of( HID_USAGE_GENERIC_Z ) > value_of( HID_USAGE_GENERIC_RZ ) && !buttons_of() );

    /* Closing the file ends its read, as cancelling does. */
    assert( horizon_async_cancel( &horizon_asyncs, xi, 0, 0, fake_now, 1 ) == 1 );
    assert( run_apc( owner.tid, 4, 0 ) == STATUS_CANCELLED && !horizon_asyncs.head );
    wine_nx_hid_close( entries[xi].object->device_file );
    entries[xi].object = NULL;
    assert( read_file( xi, 0, length, 5 ) == STATUS_INVALID_HANDLE );

    /* A program that does not read keeps the newest 32 reports, or as many as it asks for. */
    for (i = 0; i < 40; i++) { pad.sThumbLX = i; assert( wine_nx_hid_poll() == 1 ); }
    describe( ig );
    for (i = 0; i < 32; i++)
        assert( !read_file( ig, 0, length, 6 ) && value_of( HID_USAGE_GENERIC_X ) == 0x8000 + 8 + i );
    for (i = 0; i < 4; i++) { pad.sThumbLX = 100 + i; wine_nx_hid_poll(); }
    i = 2;
    assert( !device_ioctl( ig, IOCTL_SET_NUM_DEVICE_INPUT_BUFFERS, &i, sizeof(i), NULL, 0 ) );
    i = 1;
    assert( device_ioctl( ig, IOCTL_SET_NUM_DEVICE_INPUT_BUFFERS, &i, sizeof(i), NULL, 0 ) == STATUS_INVALID_PARAMETER );
    assert( !device_ioctl( ig, IOCTL_GET_NUM_DEVICE_INPUT_BUFFERS, NULL, 0, NULL, 4 ) && answer.data[0] == 2 );
    for (i = 0; i < 2; i++)
        assert( !read_file( ig, 0, length, 7 ) && value_of( HID_USAGE_GENERIC_X ) == 0x8000 + 102 + i );
    pad.sThumbLX = 1;
    wine_nx_hid_poll();
    assert( !device_ioctl( ig, IOCTL_HID_FLUSH_QUEUE, NULL, 0, NULL, 0 ) );

    /* The thread that reads is busy: after a while any other that waits ends it. */
    assert( read_file( ig, 0, length, 8 ) == STATUS_PENDING );
    pad.sThumbLX = 2;
    async_wakes = 0;
    assert( wine_nx_hid_poll() && async_wakes == 1 );
    assert( run_apc( 0x30, 8, length ) == STATUS_NOT_FOUND );
    wine_nx_hid_poll();
    assert( async_wakes == 1 );
    fake_now += HORIZON_ASYNC_STALE;
    wine_nx_hid_poll();
    assert( async_wakes == 2 && !run_apc( 0x30, 8, length ) && !horizon_asyncs.head );

    /* A pad put away is one nobody touches. */
    connected = 0;
    wine_nx_hid_poll();
    assert( !read_file( ig, 0, length, 9 ) && value_of( HID_USAGE_GENERIC_X ) == 0x8000 );

    /* It takes no output. */
    {
        struct horizon_device_io_request write = { .async = { .handle = ig } };
        horizon_server_handle_device_write( &owner, (unsigned char *)&write, request, 4 );
        assert( answer.error == STATUS_INVALID_PARAMETER && !answer.size );
    }
    assert( device_ioctl( ig, IOCTL_HID_SET_OUTPUT_REPORT, request, 4, NULL, 0 ) == STATUS_INVALID_PARAMETER );
    wine_nx_hid_close( entries[ig].object->device_file );
    assert( !wine_nx_hid_poll() );
    free( preparsed );
    puts( "HID gamepad: descriptors, reports, waiting reads, cancelling and queues passed" );
    return 0;
}
'''
structs = '\n'.join([struct('horizon_async_data'), '#define HORIZON_ASYNC_DATA_DEFINED 1', '#include "horizon_async.h"']
                    + [struct(name) for name in ('horizon_ioctl_request', 'horizon_ioctl_reply', 'horizon_device_io_request',
                                                 'horizon_device_io_reply', 'horizon_open_file_object_request',
                                                 'horizon_get_async_result_request', 'horizon_select_request')]
                    + [line for line in source.splitlines() if line.startswith('#define HORIZON_APC_RESULT_SIZE')])
fixture = (fixture.replace('@DEFINES@', defines).replace('@STRUCTS@', structs)
           .replace('@SIGNAL@', definition('horizon_server_device_signal_locked')).replace('@FUNCTIONS@', functions))

with tempfile.TemporaryDirectory() as temp:
    temp = Path(temp)
    (temp / 'check.c').write_text(fixture, errors='surrogateescape')
    flags = ['-std=gnu11', '-fms-extensions', '-Wall', '-Wno-unused-function', '-Wno-unused-value', '-Wno-format',
             '-Wno-pointer-bool-conversion',
             '-Wno-pragma-pack', '-fsanitize=address,undefined', '-fno-sanitize=alignment,nonnull-attribute', '-fshort-wchar', '-D__WINESRC__',
             '-D_WIN64', '-DWINE_UNIX_LIB', '-I', str(root / 'include'), '-I', str(root / 'dlls/ntdll/unix'),
             '-I', str(root / 'horizon-wine/source')]
    subprocess.run([os.environ.get('CC', 'clang'), *flags, str(temp / 'check.c'),
                    str(root / 'horizon-wine/source/hid_gamepad.c'), str(root / 'horizon-wine/source/hid_parser.c'),
                    str(root / 'dlls/winebus.sys/hid.c'), str(root / 'dlls/hid/hidp.c'), '-o', str(temp / 'check')], check=True)
    subprocess.run([str(temp / 'check')], check=True)
