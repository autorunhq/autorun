/* Host test for winegstreamer's parser on FFmpeg (source/media_parser.c), with
 * the calls in the order quartz_parser.c makes them, from a thread that reads
 * the file and one that takes the buffers. The files are written here, in the
 * formats games have their movies in: a grey level for each frame, darker at
 * the top than at the bottom, and a tone. tests/media_parser.sh runs it. */
#include <assert.h>
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include "initguid.h"
#include "../source/media_unix.c"
#include <libavformat/avformat.h>

#define WIDTH 160
#define HEIGHT 120
#define FPS 25
#define FRAMES 50
#define RATE 22050
#define SECOND 10000000

#define CALL(code, args) table[unix_wg_parser_##code](args)
static const unixlib_entry_t *table = wine_nx_media_unix_funcs;

/* --- the files --- */

static int grey(int frame, int y) { return 40 + frame * 2 + y / 2; }

struct output { AVStream *stream; AVCodecContext *codec; AVFrame *frame; int64_t next; };

static void encode(AVFormatContext *format, struct output *o, AVFrame *frame)
{
    AVPacket *packet = av_packet_alloc();

    assert(!avcodec_send_frame(o->codec, frame));
    while (!avcodec_receive_packet(o->codec, packet))
    {
        av_packet_rescale_ts(packet, o->codec->time_base, o->stream->time_base);
        packet->stream_index = o->stream->index;
        assert(!av_interleaved_write_frame(format, packet));
    }
    av_packet_free(&packet);
}

static void add_output(AVFormatContext *format, struct output *o, enum AVCodecID id)
{
    const AVCodec *codec = avcodec_find_encoder(id);
    BOOL video;

    assert(codec && (o->stream = avformat_new_stream(format, NULL)) && (o->codec = avcodec_alloc_context3(codec)));
    video = codec->type == AVMEDIA_TYPE_VIDEO;
    o->frame = av_frame_alloc();
    if (video)
    {
        o->codec->width = o->frame->width = WIDTH;
        o->codec->height = o->frame->height = HEIGHT;
        o->codec->pix_fmt = o->frame->format = id == AV_CODEC_ID_RAWVIDEO ? AV_PIX_FMT_BGR24 :
                                               codec->pix_fmts ? codec->pix_fmts[0] : AV_PIX_FMT_YUV420P;
        o->codec->time_base = o->stream->time_base = (AVRational){1, FPS};
        o->codec->framerate = o->stream->avg_frame_rate = (AVRational){FPS, 1};
        o->codec->gop_size = 12;
        o->codec->bit_rate = 2000000;
    }
    else
    {
        o->codec->sample_rate = id == AV_CODEC_ID_MP2 ? 44100 : RATE;
        av_channel_layout_default(&o->codec->ch_layout, 2);
        o->codec->sample_fmt = o->frame->format = codec->sample_fmts[0];
        o->codec->time_base = (AVRational){1, o->codec->sample_rate};
        o->codec->bit_rate = 128000;
    }
    o->codec->strict_std_compliance = FF_COMPLIANCE_EXPERIMENTAL;
    if (format->oformat->flags & AVFMT_GLOBALHEADER) o->codec->flags |= AV_CODEC_FLAG_GLOBAL_HEADER;
    assert(!avcodec_open2(o->codec, codec, NULL));
    if (!video)
    {
        o->frame->nb_samples = o->codec->frame_size ? o->codec->frame_size : 1024;
        o->frame->sample_rate = o->codec->sample_rate;
        av_channel_layout_copy(&o->frame->ch_layout, &o->codec->ch_layout);
    }
    assert(!av_frame_get_buffer(o->frame, 0));
    assert(!avcodec_parameters_from_context(o->stream->codecpar, o->codec));
}

static void draw(AVFrame *frame, int n)
{
    int y;

    assert(!av_frame_make_writable(frame));
    for (y = 0; y < HEIGHT; y++)
    {
        if (frame->format == AV_PIX_FMT_RGB24 || frame->format == AV_PIX_FMT_BGR24)
            memset(frame->data[0] + y * frame->linesize[0], grey(n, y), WIDTH * 3);
        else
        {
            assert(frame->format == AV_PIX_FMT_YUV420P);
            memset(frame->data[0] + y * frame->linesize[0], grey(n, y), WIDTH);
            if (y % 2) continue;
            memset(frame->data[1] + y / 2 * frame->linesize[1], 128, WIDTH / 2);
            memset(frame->data[2] + y / 2 * frame->linesize[2], 128, WIDTH / 2);
        }
    }
    frame->pts = n;
}

static void tone(AVFrame *frame, int64_t at)
{
    int i, c;

    assert(!av_frame_make_writable(frame));
    for (i = 0; i < frame->nb_samples; i++)
        for (c = 0; c < 2; c++)
        {
            double value = sin((at + i) * 2 * M_PI * 440 / frame->sample_rate) * 0.5;

            if (frame->format == AV_SAMPLE_FMT_S16) ((short *)frame->data[0])[i * 2 + c] = value * 32767;
            else if (frame->format == AV_SAMPLE_FMT_S16P) ((short *)frame->data[c])[i] = value * 32767;
            else if (frame->format == AV_SAMPLE_FMT_FLTP) ((float *)frame->data[c])[i] = value;
            else assert(0);
        }
    frame->pts = at;
}

static void write_file(const char *path, const char *muxer, enum AVCodecID video, enum AVCodecID audio)
{
    AVFormatContext *format = NULL;
    struct output out[2] = {{0}};
    int i, count = 0, v = -1, a = -1;

    assert(avformat_alloc_output_context2(&format, NULL, muxer, path) >= 0);
    if (video) add_output(format, &out[v = count++], video);
    if (audio) add_output(format, &out[a = count++], audio);
    assert(!avio_open(&format->pb, path, AVIO_FLAG_WRITE) && avformat_write_header(format, NULL) >= 0);
    for (i = 0; i < FRAMES; i++)
    {
        if (v >= 0)
        {
            draw(out[v].frame, i);
            encode(format, &out[v], out[v].frame);
        }
        while (a >= 0 && out[a].next * FPS < (int64_t)(i + 1) * out[a].codec->sample_rate)
        {
            tone(out[a].frame, out[a].next);
            out[a].next += out[a].frame->nb_samples;
            encode(format, &out[a], out[a].frame);
        }
    }
    for (i = 0; i < count; i++)
    {
        encode(format, &out[i], NULL);
        avcodec_free_context(&out[i].codec);
        av_frame_free(&out[i].frame);
    }
    assert(!av_write_trailer(format));
    avio_closep(&format->pb);
    avformat_free_context(format);
}

/* --- the program's side --- */

struct program
{
    wg_parser_t parser;
    pthread_t thread;
    const char *path;
    int fd;
    UINT64 size;
    unsigned int reads, fail_after;
    int connected;
};

/* quartz_parser.c's read_thread, which is there before the file is connected. */
static void *read_thread(void *arg)
{
    struct program *p = arg;
    BYTE *data = malloc(1 << 20);

    while (__atomic_load_n(&p->connected, __ATOMIC_ACQUIRE))
    {
        struct wg_parser_get_next_read_offset_params next = {p->parser};
        struct wg_parser_push_data_params push = {p->parser, data};
        ssize_t got;

        if (CALL(get_next_read_offset, &next)) continue;
        assert(next.size && next.size <= 1 << 20 && next.offset + next.size <= p->size);
        got = pread(p->fd, data, next.size, next.offset);
        assert(got == next.size);
        push.size = got;
        if (p->fail_after && ++p->reads > p->fail_after) push.data = NULL;
        assert(!CALL(push_data, &push));
    }
    free(data);
    return NULL;
}

static HRESULT start(struct program *p, const char *path, UINT32 flags)
{
    struct wg_parser_create_params create = {.flags = flags};
    struct wg_parser_connect_params connect = {0};
    struct stat st;

    assert((p->fd = open(path, O_RDONLY)) != -1 && !fstat(p->fd, &st));
    p->size = st.st_size;
    p->path = path;
    assert(!CALL(create, &create));
    p->parser = connect.parser = create.parser;
    connect.file_size = p->size;
    p->connected = 1;
    assert(!pthread_create(&p->thread, NULL, read_thread, p));
    return CALL(connect, &connect);
}

static void stop(struct program *p)
{
    __atomic_store_n(&p->connected, 0, __ATOMIC_RELEASE);
    assert(!CALL(disconnect, &p->parser));
    pthread_join(p->thread, NULL);
    assert(!CALL(destroy, &p->parser));
    close(p->fd);
}

static wg_parser_stream_t stream(struct program *p, unsigned int index)
{
    struct wg_parser_get_stream_params params = {p->parser, index};
    assert(!CALL(get_stream, &params) && params.stream);
    return params.stream;
}

static unsigned int stream_count(struct program *p)
{
    struct wg_parser_get_stream_count_params params = {p->parser};
    assert(!CALL(get_stream_count, &params));
    return params.count;
}

static struct wg_format current_format(wg_parser_stream_t s)
{
    struct wg_format format;
    struct wg_parser_stream_get_current_format_params params = {s, &format};
    assert(!CALL(stream_get_current_format, &params));
    return format;
}

static void enable(wg_parser_stream_t s, const struct wg_format *format)
{
    struct wg_parser_stream_enable_params params = {s, format};
    assert(!CALL(stream_enable, &params));
}

static void seek(wg_parser_stream_t s, UINT64 start, UINT64 end, DWORD end_flags)
{
    struct wg_parser_stream_seek_params params = {s, 1.0, start, end, AM_SEEKING_AbsolutePositioning, end_flags};
    assert(!CALL(stream_seek, &params));
}

static BYTE *next_buffer(struct program *p, wg_parser_stream_t s, struct wg_parser_buffer *buffer)
{
    struct wg_parser_stream_get_buffer_params get = {p->parser, s, buffer};
    struct wg_parser_stream_copy_buffer_params copy = {s};
    NTSTATUS status = CALL(stream_get_buffer, &get);
    BYTE *data;

    if (status == S_FALSE) return NULL;
    assert(!status && buffer->size && (data = malloc(buffer->size)));
    /* In two parts, and not past the end. */
    copy.data = data;
    copy.size = buffer->size / 2;
    assert(!CALL(stream_copy_buffer, &copy));
    copy.data = data + copy.size;
    copy.offset = copy.size;
    copy.size = buffer->size - copy.size;
    assert(!CALL(stream_copy_buffer, &copy));
    copy.size++;
    assert(CALL(stream_copy_buffer, &copy) == STATUS_INVALID_PARAMETER);
    assert(!CALL(stream_release_buffer, &s));
    copy.size--;
    assert(CALL(stream_copy_buffer, &copy) == VFW_E_WRONG_STATE);
    return data;
}

/* The lightness of a pixel of a frame in the format DirectShow has it in. */
static int light(const BYTE *data, const struct wg_format *format, int x, int y)
{
    int width = format->u.video.width, height = abs(format->u.video.height);

    if (format->u.video.height < 0) y = height - 1 - y;
    switch (format->u.video.format)
    {
        case WG_VIDEO_FORMAT_BGRx: return (data[(y * width + x) * 4 + 1] * 219 + 127) / 255 + 16;
        case WG_VIDEO_FORMAT_BGR: return (data[y * ((width * 3 + 3) & ~3) + x * 3 + 1] * 219 + 127) / 255 + 16;
        case WG_VIDEO_FORMAT_YUY2: return data[(y * width + x) * 2];
        case WG_VIDEO_FORMAT_UYVY: return data[(y * width + x) * 2 + 1];
        case WG_VIDEO_FORMAT_I420:
        case WG_VIDEO_FORMAT_YV12:
        case WG_VIDEO_FORMAT_NV12: return data[y * ((width + 3) & ~3) + x];
        default: assert(0); return 0;
    }
}

/* Whether a frame is the one for its time: at the top, in the middle and at
 * the bottom, as near as the codec is. */
static void check_frame(const BYTE *data, const struct wg_format *format, UINT64 pts, BOOL rgb, int off)
{
    int frame = (pts + SECOND / FPS / 2) / (SECOND / FPS), i;
    static const int rows[] = { 8, HEIGHT / 2, HEIGHT - 8 };

    for (i = 0; i < 3; i++)
    {
        int want = grey(frame, rows[i]), got = light(data, format, WIDTH / 2, rows[i]);

        if (rgb) want = (want * 219 + 127) / 255 + 16;  /* the file had it as RGB */
        if (abs(got - want) > off)
            printf("frame %d row %d: %d, not %d\n", frame, rows[i], got, want);
        assert(abs(got - want) <= off);
    }
}

static unsigned int play_video(struct program *p, wg_parser_stream_t s, const struct wg_format *format,
                               UINT64 from, UINT64 to, BOOL rgb, int off)
{
    struct wg_parser_buffer buffer;
    unsigned int count = 0;
    INT64 last = -1;
    BYTE *data;

    while ((data = next_buffer(p, s, &buffer)))
    {
        if (!(buffer.has_pts && (INT64)buffer.pts > last && buffer.pts < to && buffer.pts + SECOND / FPS > from &&
              buffer.has_duration))
            printf("buffer %u: pts %d %lld after %lld, duration %d %lld\n", count, buffer.has_pts, (long long)buffer.pts,
                   (long long)last, buffer.has_duration, (long long)buffer.duration);
        assert(buffer.has_pts && (INT64)buffer.pts > last && buffer.pts < to);
        assert(buffer.pts + SECOND / FPS > from && buffer.has_duration);
        /* ASF and MPEG files start their picture a little after their sound. */
        if (!count) assert(buffer.discontinuity && buffer.pts <= from + SECOND / 10);
        check_frame(data, format, buffer.pts, rgb, off);
        last = buffer.pts;
        free(data);
        count++;
    }
    return count;
}

/* The tone is there, for as long as it should be. */
static double play_audio(struct program *p, wg_parser_stream_t s, const struct wg_format *format, UINT64 from)
{
    struct wg_parser_buffer buffer;
    unsigned int rate = format->u.audio.rate, channels = format->u.audio.channels, total = 0, crossings = 0, i;
    BOOL first = TRUE;
    short last = 0;
    BYTE *data;

    while ((data = next_buffer(p, s, &buffer)))
    {
        const short *samples = (const short *)data;
        unsigned int count = buffer.size / 2 / channels;

        assert(buffer.size % (2 * channels) == 0 && buffer.has_pts);
        if (first) assert(buffer.pts <= from + SECOND / 5 && buffer.pts + SECOND / 5 >= from);
        else assert(llabs((INT64)(buffer.pts - from) - (INT64)total * SECOND / rate) < SECOND / 5);
        for (i = 0; i < count; i++)
        {
            if (last < 0 && samples[i * channels] >= 0) crossings++;
            last = samples[i * channels];
        }
        total += count;
        first = FALSE;
        free(data);
    }
    assert(total);
    assert(fabs((double)crossings * rate / total - 440) < 12);
    return (double)total / rate;
}

static BOOL thread_rgb;
static void *video_thread(void *arg)
{
    struct program *p = arg;
    struct wg_format format = current_format(stream(p, 0));
    return (void *)(UINT_PTR)play_video(p, stream(p, 0), &format, 0, UINT64_MAX, thread_rgb, 12);
}

static void test_file(const char *path, const char *muxer, enum AVCodecID video, enum AVCodecID audio, int off)
{
    static const wg_video_format formats[] =
    {
        WG_VIDEO_FORMAT_I420, WG_VIDEO_FORMAT_YV12, WG_VIDEO_FORMAT_NV12, WG_VIDEO_FORMAT_YUY2,
        WG_VIDEO_FORMAT_UYVY, WG_VIDEO_FORMAT_BGR, WG_VIDEO_FORMAT_BGRx,
    };
    struct program p = {0};
    struct wg_parser_stream_get_duration_params duration;
    struct wg_format format, sound;
    unsigned int i, count, expect = FRAMES;
    BOOL rgb = video == AV_CODEC_ID_CINEPAK || video == AV_CODEC_ID_RAWVIDEO;
    pthread_t thread;
    double seconds;
    void *frames;

    if (video) write_file(path, muxer, video, audio);
    else write_file(path, muxer, 0, audio);
    assert(!start(&p, path, 0));
    assert(stream_count(&p) == !!video + !!audio);
    duration.stream = stream(&p, 0);
    assert(!CALL(stream_get_duration, &duration));
    assert(duration.duration > SECOND * 19 / 10 && duration.duration < SECOND * 22 / 10);
    if (video)
    {
        format = current_format(stream(&p, 0));
        assert(format.major_type == WG_MAJOR_TYPE_VIDEO && format.u.video.format == WG_VIDEO_FORMAT_I420);
        assert(format.u.video.width == WIDTH && format.u.video.height == HEIGHT);
        assert(format.u.video.fps_n == FPS * format.u.video.fps_d);
    }
    if (audio)
    {
        sound = current_format(stream(&p, !!video));
        assert(sound.major_type == WG_MAJOR_TYPE_AUDIO && sound.u.audio.channels == 2);
        assert(sound.u.audio.format == WG_AUDIO_FORMAT_S16LE && sound.u.audio.channel_mask == 3);
    }
    /* Both streams at once, each from its own thread, as the pins do. */
    if (video && audio)
    {
        enable(stream(&p, 0), &format);
        enable(stream(&p, 1), &sound);
        thread_rgb = rgb;
        pthread_create(&thread, NULL, video_thread, &p);
        seconds = play_audio(&p, stream(&p, 1), &sound, 0);
        pthread_join(thread, &frames);
        count = (UINT_PTR)frames;
        assert(count == expect && seconds > 1.9 && seconds < 2.2);
    }
    else if (audio)
    {
        enable(stream(&p, 0), &sound);
        seconds = play_audio(&p, stream(&p, 0), &sound, 0);
        assert(seconds > 1.9 && seconds < 2.2);
        sound.u.audio.rate = 48000;
        sound.u.audio.channels = 1;
        sound.u.audio.channel_mask = 4;
        seek(stream(&p, 0), 0, 0, 0);
        enable(stream(&p, 0), &sound);
        seconds = play_audio(&p, stream(&p, 0), &sound, 0);
        assert(seconds > 1.9 && seconds < 2.2);
    }
    if (video)
    {
        if (audio)
        {
            wg_parser_stream_t other = stream(&p, 1);
            assert(!CALL(stream_disable, &other));
        }
        /* Again from the start, in every format, the right way up and not. */
        for (i = 0; i < ARRAY_SIZE(formats) * 2; i++)
        {
            format.u.video.format = formats[i / 2];
            format.u.video.height = i % 2 ? -HEIGHT : HEIGHT;
            enable(stream(&p, 0), &format);
            seek(stream(&p, 0), 0, 0, 0);
            count = play_video(&p, stream(&p, 0), &format, 0, UINT64_MAX, rgb, off);
            assert(count == expect);
        }
        /* From the middle, which has no key frame, to before the end. */
        seek(stream(&p, 0), SECOND, SECOND * 3 / 2, AM_SEEKING_AbsolutePositioning);
        count = play_video(&p, stream(&p, 0), &format, SECOND, SECOND * 3 / 2, rgb, off);
        assert(count >= FPS / 2 - 1 && count <= FPS / 2 + 2);
        /* And all of it after that. */
        seek(stream(&p, 0), 0, duration.duration, AM_SEEKING_AbsolutePositioning);
        assert(play_video(&p, stream(&p, 0), &format, 0, UINT64_MAX, rgb, off) == expect);
    }
    stop(&p);
    printf("%s: %s\n", muxer, path);
}

/* A splitter that gives the file's own packets to other filters. */
static void test_compressed(const char *path, enum wg_major_type type, wg_video_format video)
{
    struct wg_parser_stream_get_codec_format_params codec;
    struct wg_parser_buffer buffer;
    struct wg_format format, same;
    struct program p = {0};
    unsigned int count = 0, keys = 0;
    size_t total = 0;
    BYTE *data;

    assert(!start(&p, path, WG_PARSER_CREATE_FLAG_OUTPUT_COMPRESSED));
    format = current_format(stream(&p, 0));
    assert(format.major_type == type && format.u.video.width == WIDTH && format.u.video.height == HEIGHT);
    if (video) assert(format.u.video.format == video);
    codec.stream = stream(&p, 0);
    codec.format = &same;
    assert(!CALL(stream_get_codec_format, &codec) && same.major_type == type);
    enable(stream(&p, 0), &format);
    while ((data = next_buffer(&p, stream(&p, 0), &buffer)))
    {
        if (!buffer.delta) keys++;
        total += buffer.size;
        count++;
        free(data);
    }
    assert(count == FRAMES && keys >= 1 && total < FRAMES * WIDTH * HEIGHT);
    stop(&p);
}

/* What is not a movie, a file that cannot be read, and a program that leaves
 * in the middle of one. */
static void test_failures(const char *path, const char *junk)
{
    struct program p = {0};
    struct wg_parser_buffer buffer;
    struct wg_format format;
    unsigned int i;
    FILE *file = fopen(junk, "wb");
    BYTE *data;

    for (i = 0; i < 300000; i++) fputc(rand() >> 8, file);
    fclose(file);
    assert(start(&p, junk, 0) == E_FAIL && !stream_count(&p));
    stop(&p);

    /* A picture in a codec that is not there: it is for another splitter, not a
     * movie of sound alone. */
    {
        char *text;
        long size;
        int codecs = 0;

        assert((file = fopen(path, "rb")));
        fseek(file, 0, SEEK_END);
        size = ftell(file);
        rewind(file);
        assert((text = malloc(size)) && fread(text, 1, size, file) == size);
        fclose(file);
        for (i = 0; i + 4 <= size; i++)
            if (!memcmp(text + i, "FMP4", 4)) { memcpy(text + i, "XYZ1", 4); codecs++; }
        assert(codecs == 2 && (file = fopen(junk, "wb")) && fwrite(text, 1, size, file) == size);
        fclose(file);
        free(text);
        memset(&p, 0, sizeof(p));
        assert(start(&p, junk, 0) == E_FAIL && !stream_count(&p));
        stop(&p);
    }

    for (i = 1; i < 8; i++)
    {
        memset(&p, 0, sizeof(p));
        p.fail_after = i;
        if (!start(&p, path, 0))
        {
            format = current_format(stream(&p, 0));
            enable(stream(&p, 0), &format);
            while ((data = next_buffer(&p, stream(&p, 0), &buffer))) free(data);
        }
        stop(&p);
    }
    memset(&p, 0, sizeof(p));
    assert(!start(&p, path, 0));
    free(next_buffer(&p, stream(&p, 0), &buffer));
    stop(&p);
}

/* The calls of a 32-bit program, whose pointers are in the low 4 GB. */
static void test_wow64(const char *path)
{
    struct low
    {
        struct wg_format format;
        struct wg_parser_buffer buffer;
        UINT32 size;
        char text[16];
        BYTE data[1 << 20];
    } *low = mmap((void *)0x20000000, sizeof(*low), PROT_READ | PROT_WRITE,
                  MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    struct wg_parser_create_params create = {0};
    struct { wg_parser_t parser; UINT32 uri; UINT64 file_size; } connect = {0};
    struct { wg_parser_stream_t stream; UINT32 format; } format = {0};
    struct { wg_parser_t parser; wg_parser_stream_t stream; UINT32 buffer; } get = {0};
    struct { wg_parser_stream_t stream; UINT32 data, offset, size; } copy = {0};
    struct { wg_parser_stream_t stream; wg_parser_tag tag; UINT32 buffer, size; } tag = {0};
    struct program p = {0};
    unsigned int count = 0;
    struct stat st;

    assert(low != MAP_FAILED);
    assert((p.fd = open(path, O_RDONLY)) != -1 && !fstat(p.fd, &st));
    assert(!CALL(create, &create));
    p.parser = connect.parser = get.parser = create.parser;
    p.size = connect.file_size = st.st_size;
    /* The reading thread stays with the other table: its pointers are not low. */
    p.connected = 1;
    pthread_create(&p.thread, NULL, read_thread, &p);
    assert(!wine_nx_media_wow64_unix_funcs[unix_wg_parser_connect](&connect));
    get.stream = copy.stream = format.stream = tag.stream = stream(&p, 0);
    format.format = PtrToUlong(&low->format);
    assert(!wine_nx_media_wow64_unix_funcs[unix_wg_parser_stream_get_current_format](&format));
    assert(low->format.u.video.width == WIDTH);
    assert(!wine_nx_media_wow64_unix_funcs[unix_wg_parser_stream_get_codec_format](&format));
    assert(low->format.u.video.width == WIDTH);
    low->format.major_type = WG_MAJOR_TYPE_VIDEO;
    low->format.u.video.format = WG_VIDEO_FORMAT_BGRx;
    low->format.u.video.height = -HEIGHT;
    assert(!wine_nx_media_wow64_unix_funcs[unix_wg_parser_stream_enable](&format));
    get.buffer = PtrToUlong(&low->buffer);
    copy.data = PtrToUlong(low->data);
    while (!wine_nx_media_wow64_unix_funcs[unix_wg_parser_stream_get_buffer](&get))
    {
        copy.size = low->buffer.size;
        assert(copy.size == WIDTH * HEIGHT * 4);
        assert(!wine_nx_media_wow64_unix_funcs[unix_wg_parser_stream_copy_buffer](&copy));
        check_frame(low->data, &low->format, low->buffer.pts, FALSE, 12);
        assert(!CALL(stream_release_buffer, &copy.stream));
        count++;
    }
    assert(count == FRAMES);
    low->size = sizeof(low->text);
    tag.buffer = PtrToUlong(low->text);
    tag.size = PtrToUlong(&low->size);
    tag.tag = WG_PARSER_TAG_LANGUAGE;
    assert(wine_nx_media_wow64_unix_funcs[unix_wg_parser_stream_get_tag](&tag) == STATUS_NOT_FOUND);
    stop(&p);
    munmap(low, sizeof(*low));
}

int main(int argc, char **argv)
{
    /* What has no encoder here is at least there. */
    static const enum AVCodecID decoders[] =
    {
        AV_CODEC_ID_WMV3, AV_CODEC_ID_VC1, AV_CODEC_ID_MSMPEG4V1, AV_CODEC_ID_MSMPEG4V2, AV_CODEC_ID_H263, AV_CODEC_ID_H264,
        AV_CODEC_ID_MSVIDEO1, AV_CODEC_ID_MSRLE, AV_CODEC_ID_INDEO3, AV_CODEC_ID_INDEO4, AV_CODEC_ID_INDEO5, AV_CODEC_ID_MP1,
        AV_CODEC_ID_MP3, AV_CODEC_ID_AAC, AV_CODEC_ID_WMAPRO, AV_CODEC_ID_WMALOSSLESS, AV_CODEC_ID_PCM_U8,
        AV_CODEC_ID_PCM_S24LE, AV_CODEC_ID_PCM_ALAW, AV_CODEC_ID_PCM_MULAW, AV_CODEC_ID_GSM_MS,
    };
    static const char *const demuxers[] = { "mp4", "asf", "avi", "mpeg", "mpegvideo", "mp3", "wav", "aiff", "au" };
    char path[12][1024];
    unsigned int i;

    assert(argc == 2);
    setvbuf(stdout, NULL, _IOLBF, 0);
    av_log_set_level(AV_LOG_ERROR);
    for (i = 0; i < ARRAY_SIZE(decoders); i++) assert(avcodec_find_decoder(decoders[i]));
    for (i = 0; i < ARRAY_SIZE(demuxers); i++) assert(av_find_input_format(demuxers[i]));
    for (i = 0; i < ARRAY_SIZE(path); i++) snprintf(path[i], sizeof(path[i]), "%s/%u.movie", argv[1], i);
    test_file(path[0], "avi", AV_CODEC_ID_MPEG4, AV_CODEC_ID_ADPCM_MS, 12);
    test_file(path[1], "avi", AV_CODEC_ID_MSMPEG4V3, AV_CODEC_ID_PCM_S16LE, 12);
    test_file(path[2], "asf", AV_CODEC_ID_WMV2, AV_CODEC_ID_WMAV2, 12);
    test_file(path[3], "asf", AV_CODEC_ID_WMV1, AV_CODEC_ID_WMAV1, 12);
    test_file(path[4], "mpeg", AV_CODEC_ID_MPEG1VIDEO, AV_CODEC_ID_MP2, 12);
    test_file(path[5], "vob", AV_CODEC_ID_MPEG2VIDEO, AV_CODEC_ID_MP2, 12);
    test_file(path[6], "avi", AV_CODEC_ID_MPEG4, 0, 12);
    test_file(path[7], "wav", 0, AV_CODEC_ID_PCM_S16LE, 0);
    test_file(path[8], "wav", 0, AV_CODEC_ID_ADPCM_IMA_WAV, 0);
    test_file(path[9], "avi", AV_CODEC_ID_CINEPAK, AV_CODEC_ID_PCM_S16LE, 12);
    test_file(path[11], "avi", AV_CODEC_ID_RAWVIDEO, AV_CODEC_ID_PCM_S16LE, 2);
    test_compressed(path[9], WG_MAJOR_TYPE_VIDEO_CINEPAK, 0);
    test_compressed(path[4], WG_MAJOR_TYPE_VIDEO_MPEG1, 0);
    test_compressed(path[2], WG_MAJOR_TYPE_VIDEO_WMV, WG_VIDEO_FORMAT_WMV2);
    test_compressed(path[3], WG_MAJOR_TYPE_VIDEO_WMV, WG_VIDEO_FORMAT_WMV1);
    test_failures(path[0], path[10]);
    test_wow64(path[0]);
    puts("Movie parser: AVI, ASF, MPEG and WAVE files, every output format, seeking, both sides and failures passed");
    return 0;
}
