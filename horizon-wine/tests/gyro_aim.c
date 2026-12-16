/* Host test for aiming by turning the controller (source/gyro_aim.h). */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "../source/gyro_aim.h"

#define PI 3.14159265f

static int near( float a, float b ) { return fabsf( a - b ) < 0.001f + fabsf( b ) * 0.002f; }

/* Gravity, as the sensor has it, for a controller whose top edge is raised by
 * tilt: 0 lying flat, 90 degrees held up. */
static struct gyro_vector gravity_at( float tilt )
{
    return (struct gyro_vector){ 0, -sinf( tilt ), -cosf( tilt ) };
}

int main(void)
{
    struct gyro_vector still = {0}, flat = gravity_at( 0 );
    float right, down, turn, tilt;
    int x, y, last;

    /* Turning the player's way round is the same turn however it is held. */
    for (tilt = -PI / 4; tilt <= PI * 0.75f; tilt += PI / 36)
    {
        struct gyro_vector up = gravity_at( tilt );

        for (turn = -2; turn <= 2; turn += 0.25f)
        {
            struct gyro_vector rate = { 0, sinf( tilt ) * turn, cosf( tilt ) * turn };  /* anticlockwise from above */

            if (!turn) continue;
            assert( gyro_aim_velocity( rate, up, 1, &right, &down ) );
            assert( near( right, -turn ) && near( down, 0 ) );
            assert( gyro_aim_velocity( rate, up, 2.5f, &right, &down ) && near( right, -2.5f * turn ) );
        }
        /* Raising the top edge looks up. */
        assert( gyro_aim_velocity( (struct gyro_vector){ 0.5f, 0, 0 }, up, 1, &right, &down ) );
        assert( near( right, 0 ) && near( down, -0.5f ) );
    }
    /* Held up, rolling it like a wheel is not a turn; at 45 degrees it is one. */
    assert( !gyro_aim_velocity( (struct gyro_vector){ 0, 0, 1 }, gravity_at( PI / 2 ), 1, &right, &down ) );
    assert( gyro_aim_velocity( (struct gyro_vector){ 0, 0, 1 }, gravity_at( PI / 4 ), 1, &right, &down ) );
    assert( right < -0.99f && right >= -1.0f );
    /* Shaken, or with no gravity known, it is the turn about its face. */
    assert( gyro_aim_velocity( (struct gyro_vector){ 0, 3, 1 }, (struct gyro_vector){ 0, 4, 0 }, 1, &right, &down ) );
    assert( near( right, -1 ) );
    assert( gyro_aim_velocity( (struct gyro_vector){ 0, 3, 1 }, still, 1, &right, &down ) && near( right, -1 ) );

    /* At rest nothing moves, and the first turn comes in without a jump. */
    assert( !gyro_aim_velocity( still, flat, 5, &right, &down ) );
    assert( !gyro_aim_velocity( (struct gyro_vector){ 0.002f, 0, -0.002f }, flat, 5, &right, &down ) );
    assert( gyro_aim_velocity( (struct gyro_vector){ 0, 0, 0.0031f }, flat, 1, &right, &down ) && right > -0.0001f && right <= 0 );
    assert( gyro_aim_velocity( (struct gyro_vector){ 0, 0, 0.0149f }, flat, 1, &right, &down ) && right < -0.0145f );
    assert( !gyro_aim_velocity( (struct gyro_vector){ NAN, NAN, NAN }, flat, 1, &right, &down ) );

    /* On the stick: none for none, past what games ignore soon, more for more,
     * all the way at about half a turn a second, and never past its end. */
    x = 123; y = -456;
    gyro_aim_stick( 0, 0, &x, &y );
    assert( x == 123 && y == -456 );
    for (last = 0, turn = 0.001f; turn < 2; turn *= 1.1f)
    {
        x = y = 0;
        gyro_aim_stick( turn, 0, &x, &y );
        assert( x >= last && x <= 32767 && !y );
        if (turn > GYRO_AIM_STICK_SOFT) assert( x > 4600 );
        last = x;
    }
    assert( last == 32767 );
    x = y = 0;
    gyro_aim_stick( 0, 0.1f, &x, &y );
    assert( !x && y < -4600 );  /* down is negative on a stick */
    /* With the stick already out, only the turn is added to it. */
    x = 20000; y = 0;
    gyro_aim_stick( -0.1f, 0, &x, &y );
    assert( abs( x - (20000 - 6553) ) <= 1 && !y );
    x = 32000; y = 32000;
    gyro_aim_stick( 1, -1, &x, &y );
    assert( x == 32767 && y == 32767 );
    puts( "Gyro aiming: any way of holding it, at rest, and as a stick passed" );
    return 0;
}
