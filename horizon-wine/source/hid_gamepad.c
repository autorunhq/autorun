/* Copyright 2026 Aleksandr Semenenko and the Wine-NX contributors. LGPL-2.1-or-later.
 * From Carafe, https://github.com/carafe-nx/carafe, runtime/overlay/carafe_hid.c.
 *
 * The controller as the HID devices Windows shows for an Xbox 360 pad. XInput
 * asks the runtime for the pad (xinput_unix.c); DirectInput 8 and
 * Windows.Gaming.Input look for it among the HID devices, as programs that
 * open one themselves do. Under Wine those come from drivers in a process of
 * their own (winebus.sys, winexinput.sys and hidclass.sys), which cannot start
 * here, so the in-process server asks this file instead (horizon.c,
 * HORIZON_SERVER_OBJECT_DEVICE).
 *
 * As winexinput.sys does, there are two: &IG_, whose descriptor and reports are
 * those of Windows' own driver, with both triggers on one axis, and &XI_,
 * Wine's, with every axis, which Windows.Gaming.Input uses. The descriptors and
 * what hid.dll reads them with are made by Wine's own code, from winebus.sys
 * and hidparse.sys. */
#include <pthread.h>
#include <stdarg.h>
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
#include "ddk/wdm.h"
#include "ddk/hidclass.h"
#include "ddk/hidpddi.h"
#include "xinput.h"
#include "wine/hid.h"
#include "../../dlls/winebus.sys/unix_private.h"
#include "hid_gamepad.h"

#define VENDOR_ID  0x045e
#define PRODUCT_ID 0x028e
#define VERSION    0x0114

#define REPORT_MAX 64
/* What hidclass.sys keeps for each file unless it is told another number. */
#define QUEUE_DEFAULT 32
#define QUEUE_MIN     2
#define QUEUE_MAX     512

#include "../../dlls/winebus.sys/psh_hid_macros.h"

/* winexinput.sys's, which is the XUSB driver's. */
static const BYTE gamepad_descriptor[] =
{
    USAGE_PAGE(1, HID_USAGE_PAGE_GENERIC),
    USAGE(1, HID_USAGE_GENERIC_GAMEPAD),
    COLLECTION(1, Application),
        USAGE(1, 0),
        COLLECTION(1, Physical),
            USAGE(1, HID_USAGE_GENERIC_X),
            USAGE(1, HID_USAGE_GENERIC_Y),
            LOGICAL_MAXIMUM(2, 0xffff),
            PHYSICAL_MAXIMUM(2, 0xffff),
            REPORT_SIZE(1, 16),
            REPORT_COUNT(1, 2),
            INPUT(1, Data|Var|Abs),
        END_COLLECTION,

        COLLECTION(1, Physical),
            USAGE(1, HID_USAGE_GENERIC_RX),
            USAGE(1, HID_USAGE_GENERIC_RY),
            REPORT_COUNT(1, 2),
            INPUT(1, Data|Var|Abs),
        END_COLLECTION,

        COLLECTION(1, Physical),
            USAGE(1, HID_USAGE_GENERIC_Z),
            REPORT_COUNT(1, 1),
            INPUT(1, Data|Var|Abs),
        END_COLLECTION,

        USAGE_PAGE(1, HID_USAGE_PAGE_BUTTON),
        USAGE_MINIMUM(1, 1),
        USAGE_MAXIMUM(1, 10),
        LOGICAL_MAXIMUM(1, 1),
        PHYSICAL_MAXIMUM(1, 1),
        REPORT_COUNT(1, 10),
        REPORT_SIZE(1, 1),
        INPUT(1, Data|Var|Abs),

        USAGE_PAGE(1, HID_USAGE_PAGE_GENERIC),
        USAGE(1, HID_USAGE_GENERIC_HATSWITCH),
        LOGICAL_MINIMUM(1, 1),
        LOGICAL_MAXIMUM(1, 8),
        PHYSICAL_MAXIMUM(2, 0x103b),
        REPORT_SIZE(1, 4),
        REPORT_COUNT(4, 1),
        UNIT(1, 0x0e),
        INPUT(1, Data|Var|Abs|Null),

        REPORT_COUNT(1, 18),
        REPORT_SIZE(1, 1),
        INPUT(1, Cnst|Var|Abs),
    END_COLLECTION,
};

#include "../../dlls/winebus.sys/pop_hid_macros.h"

/* winexinput.sys's struct gamepad_state, after the report's number. */
struct gamepad_report
{
    WORD lx, ly, rx, ry, trigger, buttons, padding;
};

struct hid_file;

struct hid_device
{
    const WCHAR *name;  /* what the device interface in the registry links to */
    const char *label;
    HIDP_DEVICE_DESC desc;
    BYTE report[REPORT_MAX];  /* the pad now */
    struct hid_file *files;
    int opened, read;
};

struct hid_file
{
    struct hid_device *device;
    struct hid_file *next;
    BYTE (*reports)[REPORT_MAX];  /* the oldest count from first on, of length */
    ULONG length, first, count;
};

static struct hid_device devices[] =
{
    { .name = HID_GAMEPAD_IG_LINK, .label = "IG_00" },
    { .name = HID_GAMEPAD_XI_LINK, .label = "XI_00" },
};
enum { DEVICE_IG, DEVICE_XI, DEVICE_COUNT };

static pthread_mutex_t hid_mutex = PTHREAD_MUTEX_INITIALIZER;
static struct unix_device *xi_device;  /* winebus's, which only writes the descriptor and the report */
static XINPUT_GAMEPAD last_pad;
static int prepared;                   /* 1, or -1 when the devices could not be made */
static int open_files;

static void trace( const char *format, ... )
{
    char message[160];
    va_list args;

    va_start( args, format );
    vsnprintf( message, sizeof(message), format, args );
    va_end( args );
    wine_nx_runtime_trace( message );
}

/* For winebus.sys's hid.c, in place of its unixlib.c. */
void *raw_device_create( const struct raw_device_vtbl *vtbl, SIZE_T size )
{
    struct unix_device *device;

    if (!(device = calloc( 1, size ))) return NULL;
    device->vtbl = vtbl;
    device->ref = 1;
    return device;
}

/* The pad has no force feedback here, so winebus's code calls none of these. */
static const struct hid_device_vtbl xi_vtbl;

static int prepare_device( struct hid_device *device, const BYTE *descriptor, ULONG size )
{
    return HidP_GetCollectionDescription( (PHIDP_REPORT_DESCRIPTOR)descriptor, size, PagedPool,
                                          &device->desc ) == HIDP_STATUS_SUCCESS &&
           device->desc.CollectionDescLength == 1 && device->desc.CollectionDesc[0].InputLength <= REPORT_MAX;
}

static ULONG report_length( const struct hid_device *device )
{
    return device->desc.CollectionDesc[0].InputLength;
}

/* winexinput.sys's set_state_from_pad, through winebus.sys's report writer. */
static void write_xi_report( const XINPUT_GAMEPAD *pad )
{
    static const WORD buttons[] =
    {
        XINPUT_GAMEPAD_A, XINPUT_GAMEPAD_B, XINPUT_GAMEPAD_X, XINPUT_GAMEPAD_Y,
        XINPUT_GAMEPAD_LEFT_SHOULDER, XINPUT_GAMEPAD_RIGHT_SHOULDER, XINPUT_GAMEPAD_BACK, XINPUT_GAMEPAD_START,
        XINPUT_GAMEPAD_LEFT_THUMB, XINPUT_GAMEPAD_RIGHT_THUMB,
        XINPUT_GAMEPAD_DPAD_UP, XINPUT_GAMEPAD_DPAD_RIGHT, XINPUT_GAMEPAD_DPAD_DOWN, XINPUT_GAMEPAD_DPAD_LEFT,
    };
    unsigned int i;

    hid_device_set_abs_axis( xi_device, 0, pad->sThumbLX );
    hid_device_set_abs_axis( xi_device, 1, pad->sThumbLY );
    hid_device_set_abs_axis( xi_device, 2, pad->sThumbRX );
    hid_device_set_abs_axis( xi_device, 3, pad->sThumbRY );
    hid_device_set_abs_axis( xi_device, 4, pad->bLeftTrigger * 257 / 2 );
    hid_device_set_abs_axis( xi_device, 5, pad->bRightTrigger * 257 / 2 );
    hid_device_set_hatswitch_x( xi_device, 0, !!(pad->wButtons & XINPUT_GAMEPAD_DPAD_RIGHT) -
                                              !!(pad->wButtons & XINPUT_GAMEPAD_DPAD_LEFT) );
    hid_device_set_hatswitch_y( xi_device, 0, !!(pad->wButtons & XINPUT_GAMEPAD_DPAD_DOWN) -
                                              !!(pad->wButtons & XINPUT_GAMEPAD_DPAD_UP) );
    for (i = 0; i < ARRAY_SIZE(buttons); i++) hid_device_set_button( xi_device, i, !!(pad->wButtons & buttons[i]) );
    hid_device_sync_report( xi_device );
    memcpy( devices[DEVICE_XI].report, xi_device->hid_device_state.report_buf, xi_device->hid_device_state.report_len );
}

static void write_ig_report( const XINPUT_GAMEPAD *pad )
{
    static const WORD buttons[] =
    {
        XINPUT_GAMEPAD_A, XINPUT_GAMEPAD_B, XINPUT_GAMEPAD_X, XINPUT_GAMEPAD_Y,
        XINPUT_GAMEPAD_LEFT_SHOULDER, XINPUT_GAMEPAD_RIGHT_SHOULDER, XINPUT_GAMEPAD_BACK, XINPUT_GAMEPAD_START,
        XINPUT_GAMEPAD_LEFT_THUMB, XINPUT_GAMEPAD_RIGHT_THUMB,
    };
    const struct hid_device_state *xi = &xi_device->hid_device_state;
    unsigned int i, hat = xi->report_buf[xi->hatswitch_start] & 0x0f;
    struct gamepad_report report;

    report.lx = pad->sThumbLX + 0x8000;
    report.ly = 0x7fff - pad->sThumbLY;  /* down is positive */
    report.rx = pad->sThumbRX + 0x8000;
    report.ry = 0x7fff - pad->sThumbRY;
    report.trigger = 0x8000 + (pad->bLeftTrigger - pad->bRightTrigger) * 128;
    report.buttons = hat >= 1 && hat <= 8 ? hat << ARRAY_SIZE(buttons) : 0;
    report.padding = 0;
    for (i = 0; i < ARRAY_SIZE(buttons); i++) if (pad->wButtons & buttons[i]) report.buttons |= 1 << i;
    devices[DEVICE_IG].report[0] = 0;
    memcpy( devices[DEVICE_IG].report + 1, &report, sizeof(report) );
}

static void write_reports( const XINPUT_GAMEPAD *pad )
{
    last_pad = *pad;
    write_xi_report( pad );
    write_ig_report( pad );  /* takes the hat switch of the other */
}

/* Called with hid_mutex held. */
static int prepare(void)
{
    static const USAGE_AND_PAGE usage = { .Usage = HID_USAGE_GENERIC_GAMEPAD, .UsagePage = HID_USAGE_PAGE_GENERIC };
    static const XINPUT_GAMEPAD released;

    if (prepared) return prepared > 0;
    prepared = -1;
    if (!(xi_device = hid_device_create( &xi_vtbl, sizeof(*xi_device) )) ||
        !hid_device_begin_report_descriptor( xi_device, &usage ) || !hid_device_add_gamepad( xi_device ) ||
        !hid_device_end_report_descriptor( xi_device ) ||
        !prepare_device( &devices[DEVICE_XI], xi_device->hid_report_descriptor.data,
                         xi_device->hid_report_descriptor.size ) ||
        !prepare_device( &devices[DEVICE_IG], gamepad_descriptor, sizeof(gamepad_descriptor) ) ||
        report_length( &devices[DEVICE_XI] ) != xi_device->hid_device_state.report_len ||
        report_length( &devices[DEVICE_IG] ) != sizeof(struct gamepad_report) + 1)
        return 0;
    write_reports( &released );
    return (prepared = 1);
}

int wine_nx_hid_gamepad_available(void)
{
    int ret;

    if (!wine_nx_xinput_presented())
    {
        trace( "[HID] no gamepad device: the controls are a keyboard and a mouse" );
        return 0;
    }
    pthread_mutex_lock( &hid_mutex );
    ret = prepare();
    pthread_mutex_unlock( &hid_mutex );
    trace( "[HID] %s", ret ? "the controller is also a HID gamepad, for DirectInput and Windows.Gaming.Input"
                           : "no gamepad device: its descriptors do not parse" );
    return ret;
}

static void queue_report( struct hid_file *file, const BYTE *report )
{
    if (file->count == file->length)  /* a program that does not read loses the oldest */
    {
        file->first = (file->first + 1) % file->length;
        file->count--;
    }
    memcpy( file->reports[(file->first + file->count++) % file->length], report, REPORT_MAX );
}

static NTSTATUS set_queue_length( struct hid_file *file, ULONG length )
{
    BYTE (*reports)[REPORT_MAX];
    ULONG i, keep = min( file->count, length );

    if (length < QUEUE_MIN || length > QUEUE_MAX) return STATUS_INVALID_PARAMETER;
    if (!(reports = calloc( length, REPORT_MAX ))) return STATUS_NO_MEMORY;
    for (i = 0; i < keep; i++)  /* the newest ones */
        memcpy( reports[i], file->reports[(file->first + file->count - keep + i) % file->length], REPORT_MAX );
    free( file->reports );
    file->reports = reports;
    file->length = length;
    file->first = 0;
    file->count = keep;
    return STATUS_SUCCESS;
}

static int same_name( const WCHAR *link, const unsigned short *name, unsigned int bytes )
{
    unsigned int i;

    for (i = 0; i < bytes / sizeof(WCHAR) && link[i]; i++)
    {
        WCHAR a = link[i], b = name[i];

        if (a >= 'A' && a <= 'Z') a += 'a' - 'A';
        if (b >= 'A' && b <= 'Z') b += 'a' - 'A';
        if (a != b) return 0;
    }
    return i == bytes / sizeof(WCHAR) && !link[i];
}

void *wine_nx_hid_open( const unsigned short *name, unsigned int bytes )
{
    const char *first = NULL;
    struct hid_file *file = NULL;
    unsigned int i;

    for (i = 0; i < DEVICE_COUNT; i++) if (same_name( devices[i].name, name, bytes )) break;
    if (i == DEVICE_COUNT) return NULL;

    pthread_mutex_lock( &hid_mutex );
    if (prepared > 0 && (file = calloc( 1, sizeof(*file) )))
    {
        if ((file->reports = calloc( QUEUE_DEFAULT, REPORT_MAX )))
        {
            file->device = &devices[i];
            file->length = QUEUE_DEFAULT;
            /* The pad as it is, or its axes are in a corner until it changes. */
            queue_report( file, file->device->report );
            file->next = file->device->files;
            file->device->files = file;
            open_files++;
            if (!file->device->opened) first = file->device->label;
            file->device->opened = 1;
        }
        else
        {
            free( file );
            file = NULL;
        }
    }
    pthread_mutex_unlock( &hid_mutex );
    if (first) trace( "[HID] the program opened the gamepad, %s", first );
    return file;
}

void wine_nx_hid_close( void *ptr )
{
    struct hid_file *file = ptr, **link;

    pthread_mutex_lock( &hid_mutex );
    for (link = &file->device->files; *link != file; link = &(*link)->next) {}
    *link = file->next;
    open_files--;
    pthread_mutex_unlock( &hid_mutex );
    free( file->reports );
    free( file );
}

/* hidclass.sys's ioctl_handler. The output buffer holds what the program put
 * in it, which is where HidD_GetInputReport has the report's number. */
unsigned int wine_nx_hid_ioctl( void *ptr, unsigned int code, const unsigned char *in, unsigned int in_size,
                                unsigned char *out, unsigned int out_max, unsigned int *out_size )
{
    static const WCHAR product[] = HID_GAMEPAD_PRODUCT;
    struct hid_file *file = ptr;
    const HIDP_COLLECTION_DESC *collection = &file->device->desc.CollectionDesc[0];
    unsigned int status = STATUS_SUCCESS;
    ULONG value = 0;

    *out_size = 0;
    pthread_mutex_lock( &hid_mutex );
    switch (code)
    {
    case IOCTL_HID_GET_POLL_FREQUENCY_MSEC:
        if (out_max < sizeof(value)) status = STATUS_BUFFER_OVERFLOW;
        else memcpy( out, &value, *out_size = sizeof(value) );
        break;
    case IOCTL_HID_SET_POLL_FREQUENCY_MSEC:
        if (in_size < sizeof(value)) status = STATUS_BUFFER_TOO_SMALL;
        break;
    case IOCTL_HID_GET_PRODUCT_STRING:
        *out_size = sizeof(product);
        if (out_max < sizeof(product)) status = STATUS_BUFFER_TOO_SMALL;
        else memcpy( out, product, sizeof(product) );
        break;
    case IOCTL_HID_GET_COLLECTION_INFORMATION:
    {
        HID_COLLECTION_INFORMATION info = { .DescriptorSize = collection->PreparsedDataLength,
                                            .VendorID = VENDOR_ID, .ProductID = PRODUCT_ID, .VersionNumber = VERSION };

        *out_size = sizeof(info);
        if (out_max < sizeof(info)) status = STATUS_BUFFER_OVERFLOW;
        else memcpy( out, &info, sizeof(info) );
        break;
    }
    case IOCTL_HID_GET_COLLECTION_DESCRIPTOR:
        *out_size = collection->PreparsedDataLength;
        if (out_max < collection->PreparsedDataLength) status = STATUS_INVALID_BUFFER_SIZE;
        else memcpy( out, collection->PreparsedData, collection->PreparsedDataLength );
        break;
    case IOCTL_SET_NUM_DEVICE_INPUT_BUFFERS:
        if (in_size != sizeof(value)) status = STATUS_BUFFER_OVERFLOW;
        else
        {
            memcpy( &value, in, sizeof(value) );
            status = set_queue_length( file, value );
        }
        break;
    case IOCTL_GET_NUM_DEVICE_INPUT_BUFFERS:
        if (out_max < sizeof(file->length)) status = STATUS_BUFFER_TOO_SMALL;
        else memcpy( out, &file->length, *out_size = sizeof(file->length) );
        break;
    case IOCTL_HID_GET_INPUT_REPORT:
        if (!out_max) status = STATUS_INVALID_USER_BUFFER;
        else if (out[0] != file->device->desc.ReportIDs[0].ReportID || out_max < report_length( file->device ))
            status = STATUS_INVALID_PARAMETER;
        else memcpy( out, file->device->report, *out_size = report_length( file->device ) );
        break;
    case IOCTL_HID_FLUSH_QUEUE:
        file->count = 0;
        break;
    case IOCTL_HID_GET_SERIALNUMBER_STRING:
    case IOCTL_HID_GET_MANUFACTURER_STRING:
    case IOCTL_HID_GET_FEATURE:
    case IOCTL_HID_SET_FEATURE:
    case IOCTL_HID_SET_OUTPUT_REPORT:  /* it has none of these */
        status = STATUS_INVALID_PARAMETER;
        break;
    default:
        status = STATUS_NOT_SUPPORTED;
        break;
    }
    pthread_mutex_unlock( &hid_mutex );
    return status;
}

unsigned int wine_nx_hid_read( void *ptr, unsigned char *out, unsigned int out_max, unsigned int *out_size )
{
    struct hid_file *file = ptr;
    unsigned int status = STATUS_PENDING;
    const char *first = NULL;

    *out_size = 0;
    if (out_max < report_length( file->device )) return STATUS_INVALID_BUFFER_SIZE;
    pthread_mutex_lock( &hid_mutex );
    if (file->count)
    {
        memcpy( out, file->reports[file->first], *out_size = report_length( file->device ) );
        file->first = (file->first + 1) % file->length;
        file->count--;
        status = STATUS_SUCCESS;
        if (!file->device->read) first = file->device->label;
        file->device->read = 1;
    }
    pthread_mutex_unlock( &hid_mutex );
    if (first) trace( "[HID] the program reads the gamepad, %s", first );
    return status;
}

unsigned int wine_nx_hid_write( void *ptr, const unsigned char *in, unsigned int size, unsigned int *written )
{
    *written = 0;
    return size ? STATUS_INVALID_PARAMETER : STATUS_INVALID_USER_BUFFER;  /* no output reports */
}

int wine_nx_hid_poll(void)
{
    int files = __atomic_load_n( &open_files, __ATOMIC_RELAXED );
    XINPUT_GAMEPAD pad;
    unsigned int i;

    if (!files) return 0;
    if (!wine_nx_xinput_player( &pad )) memset( &pad, 0, sizeof(pad) );
    pthread_mutex_lock( &hid_mutex );
    if (memcmp( &pad, &last_pad, sizeof(pad) ))  /* a pad says when it changes */
    {
        struct hid_file *file;

        write_reports( &pad );
        for (i = 0; i < DEVICE_COUNT; i++)
            for (file = devices[i].files; file; file = file->next) queue_report( file, devices[i].report );
    }
    pthread_mutex_unlock( &hid_mutex );
    wine_nx_device_reports();
    return files;
}
