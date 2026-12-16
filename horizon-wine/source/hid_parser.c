/* LGPL-2.1-or-later.
 * Wine's HID report descriptor parser, hidparse.sys, in the runtime: what it
 * makes of hid_gamepad.c's descriptors is what hid.dll reads them with. It is
 * a driver's, with the kernel's memory functions. */
#include <stdlib.h>

#define ExAllocatePool(type, size) malloc( size )
#define ExFreePool(ptr) free( ptr )
#define DriverEntry hidparse_DriverEntry

#include "../../dlls/hidparse.sys/main.c"
