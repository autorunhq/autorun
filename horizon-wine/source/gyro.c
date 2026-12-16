/* Player 1's motion sensor, for aiming (gyro_aim.h). LGPL-2.1-or-later. */
#include <pthread.h>
#include <switch.h>
#include "input_profile.h"
#include "gyro_aim.h"

enum { SENSOR_FULL_KEY, SENSOR_LEFT, SENSOR_RIGHT, SENSOR_HANDHELD, SENSOR_COUNT };

static HidSixAxisSensorHandle sensors[SENSOR_COUNT];
static pthread_once_t sensors_once = PTHREAD_ONCE_INIT;

/* Not before a program's settings ask for it: they cost the controllers' batteries. */
static void sensors_start(void)
{
    unsigned int i;

    hidGetSixAxisSensorHandles( &sensors[SENSOR_FULL_KEY], 1, HidNpadIdType_No1, HidNpadStyleTag_NpadFullKey );
    hidGetSixAxisSensorHandles( &sensors[SENSOR_LEFT], 2, HidNpadIdType_No1, HidNpadStyleTag_NpadJoyDual );
    hidGetSixAxisSensorHandles( &sensors[SENSOR_HANDHELD], 1, HidNpadIdType_Handheld, HidNpadStyleTag_NpadHandheld );
    for (i = 0; i < SENSOR_COUNT; i++) hidStartSixAxisSensor( sensors[i] );
}

/* The sensor has a sample every 5 ms or so: the turn is that of the last few,
 * and gravity that of all there are, which a moving hand disturbs less. */
static int read_sensor( unsigned int sensor, struct gyro_vector *rate, struct gyro_vector *gravity )
{
    HidSixAxisSensorState states[16];
    size_t i, count = hidGetSixAxisSensorStates( sensors[sensor], states, 4 );

    if (!count) return 0;
    for (i = 0; i < count; i++)
    {
        rate->x += states[i].angular_velocity.x / count;
        rate->y += states[i].angular_velocity.y / count;
        rate->z += states[i].angular_velocity.z / count;
    }
    count = hidGetSixAxisSensorStates( sensors[sensor], states, 16 );
    for (i = 0; i < count; i++)
    {
        gravity->x += states[i].acceleration.x / count;
        gravity->y += states[i].acceleration.y / count;
        gravity->z += states[i].acceleration.z / count;
    }
    return 1;
}

/* How fast the controller turns, in turns per second to the right and down,
 * when the settings have it aim with these buttons held. */
int wine_nx_gyro_velocity( const struct input_profile *profile, u32 style, u64 held, float *right, float *down )
{
    struct gyro_vector rate = {0}, gravity = {0};
    unsigned int sensor;

    if (!input_gyro_active( profile, held )) return 0;
    pthread_once( &sensors_once, sensors_start );
    if (style & HidNpadStyleTag_NpadHandheld) sensor = SENSOR_HANDHELD;
    else if (style & HidNpadStyleTag_NpadFullKey) sensor = SENSOR_FULL_KEY;
    else if (style & HidNpadStyleTag_NpadJoyDual)
        sensor = profile->gyro_joycon == INPUT_GYRO_LEFT ? SENSOR_LEFT : SENSOR_RIGHT;
    else return 0;  /* one Joy-Con alone, held sideways */
    return read_sensor( sensor, &rate, &gravity ) &&
           gyro_aim_velocity( rate, gravity, profile->gyro_speed / 100.0f, right, down );
}
