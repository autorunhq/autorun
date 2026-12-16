/*
 * Aiming by turning the controller: what its motion sensor says, as the turn of
 * a mouse or of a right stick. LGPL-2.1-or-later.
 * The thresholds and gains are Carafe's, https://github.com/carafe-nx/carafe,
 * runtime/patches/autorun/0203 and 0204.
 *
 * The sensor's axes are the controller's: x to its right, y to its top edge and
 * z out of its face. Lying flat, turning it left and right is a turn about z;
 * held up, as the console is in its player's hands, it is one about y, and in
 * between about some of each. Gravity says which: the turn is taken about the
 * way that is up, whatever way the controller is held.
 */
#ifndef WINE_NX_GYRO_AIM_H
#define WINE_NX_GYRO_AIM_H

#include <math.h>

#define GYRO_AIM_POINTER_SPEED 9000.0f  /* pixels for a whole turn */
#define GYRO_AIM_STILL  0.003f          /* turns per second: below, the hand and the sensor at rest */
#define GYRO_AIM_STEADY 0.015f          /* from here the turn counts in full */

/* A hand seldom turns about the exact vertical: up to 45 degrees off it, the
 * turn counts in full. */
#define GYRO_AIM_RELAX 1.41f

struct gyro_vector { float x, y, z; };

/* The turn in turns per second, right and down positive, from the sensor's
 * angular velocity and its acceleration, which at rest points down with length
 * 1. Returns 0 when the controller is held still. */
static inline int gyro_aim_velocity( struct gyro_vector rate, struct gyro_vector gravity, float sensitivity,
                                     float *right, float *down )
{
    float length = sqrtf( gravity.x * gravity.x + gravity.y * gravity.y + gravity.z * gravity.z );
    float left = rate.z, size;

    if (length > 0.5f && length < 1.5f)  /* or it is being shaken */
    {
        float about = -(rate.y * gravity.y + rate.z * gravity.z) / length;
        float most = sqrtf( rate.y * rate.y + rate.z * rate.z );

        left = copysignf( fminf( fabsf( about ) * GYRO_AIM_RELAX, most ), about );
    }
    *right = -left;
    *down = -rate.x;
    size = sqrtf( left * left + rate.x * rate.x );
    if (!(size > GYRO_AIM_STILL)) return 0;
    if (size < GYRO_AIM_STEADY) sensitivity *= (size - GYRO_AIM_STILL) / (GYRO_AIM_STEADY - GYRO_AIM_STILL);
    *right *= sensitivity;
    *down *= sensitivity;
    return 1;
}

#define GYRO_AIM_STICK_MAX   32767.0f
#define GYRO_AIM_STICK_SPEED 65535.0f  /* at 100%, the stick is all the way at half a turn per second */
#define GYRO_AIM_STICK_START 4600.0f   /* a game ignores the stick's first 14% or so */
#define GYRO_AIM_STICK_SOFT  0.025f    /* turns per second over which that start comes in */

/* Adds the turn to a right stick at x, y (up positive), which the program then
 * reads as the stick: past the middle it ignores, so that a small turn does
 * something, unless the stick is out there already. */
static inline void gyro_aim_stick( float right, float down, int *x, int *y )
{
    float turn = sqrtf( right * right + down * down ), stick = sqrtf( (float)*x * *x + (float)*y * *y );
    float start, size;

    if (!(turn > 0)) return;
    start = GYRO_AIM_STICK_START * fminf( turn / GYRO_AIM_STICK_SOFT, 1 ) * fmaxf( 1 - stick / GYRO_AIM_STICK_START, 0 );
    size = start + turn * GYRO_AIM_STICK_SPEED * (GYRO_AIM_STICK_MAX - start) / GYRO_AIM_STICK_MAX;
    *x = lroundf( fmaxf( -GYRO_AIM_STICK_MAX, fminf( GYRO_AIM_STICK_MAX, *x + right / turn * size ) ) );
    *y = lroundf( fmaxf( -GYRO_AIM_STICK_MAX, fminf( GYRO_AIM_STICK_MAX, *y - down / turn * size ) ) );
}

#endif
