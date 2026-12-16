/* The controller as a HID device (hid_gamepad.c), between the in-process server,
 * the registry it fills and the input thread. LGPL-2.1-or-later. */
#ifndef WINE_NX_HID_GAMEPAD_H
#define WINE_NX_HID_GAMEPAD_H

#define HID_GAMEPAD_PRODUCT u"Controller (XBOX 360 For Windows)"
/* The names the registry gives the programs, as the server gets them. */
#define HID_GAMEPAD_IG_LINK u"\\??\\HID#VID_045E&PID_028E&IG_00#0000#{4d1e55b2-f16f-11cf-88cb-001111000030}"
#define HID_GAMEPAD_XI_LINK u"\\??\\HID#VID_045E&PID_028E&XI_00#0000#{6c53d5fd-6480-440f-b618-476750c5e1a6}"

/* Whether to tell programs of it: the controls are a controller, not keys. */
int wine_nx_hid_gamepad_available(void);

/* The server's device file. */
void *wine_nx_hid_open( const unsigned short *name, unsigned int bytes );
void wine_nx_hid_close( void *file );
unsigned int wine_nx_hid_ioctl( void *file, unsigned int code, const unsigned char *in, unsigned int in_size,
                                unsigned char *out, unsigned int out_max, unsigned int *out_size );
unsigned int wine_nx_hid_read( void *file, unsigned char *out, unsigned int out_max, unsigned int *out_size );
unsigned int wine_nx_hid_write( void *file, const unsigned char *in, unsigned int size, unsigned int *written );
void wine_nx_device_reports(void);  /* horizon.c */

/* Look at the controller; returns whether any program has the device open. */
int wine_nx_hid_poll(void);

/* xinput_unix.c: the pad as XInput has it, and whether it has one. */
int wine_nx_xinput_player( XINPUT_GAMEPAD *gamepad );
int wine_nx_xinput_presented(void);

void wine_nx_runtime_trace( const char *msg );

#endif
