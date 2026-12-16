/* SPDX-License-Identifier: LGPL-2.1-or-later */
/* The wg_parser calls of winegstreamer's unix library (media_parser.c), for
 * media_unix.c's tables; the wow64 ones are for 32-bit programs. */
#ifndef WINE_NX_MEDIA_PARSER_H
#define WINE_NX_MEDIA_PARSER_H

NTSTATUS media_parser_create(void *args);
NTSTATUS media_parser_destroy(void *args);
NTSTATUS media_parser_connect(void *args);
NTSTATUS media_parser_disconnect(void *args);
NTSTATUS media_parser_get_next_read_offset(void *args);
NTSTATUS media_parser_push_data(void *args);
NTSTATUS media_parser_get_stream_count(void *args);
NTSTATUS media_parser_get_stream(void *args);
NTSTATUS media_parser_get_current_format(void *args);
NTSTATUS media_parser_get_codec_format(void *args);
NTSTATUS media_parser_enable(void *args);
NTSTATUS media_parser_disable(void *args);
NTSTATUS media_parser_get_buffer(void *args);
NTSTATUS media_parser_copy_buffer(void *args);
NTSTATUS media_parser_release_buffer(void *args);
NTSTATUS media_parser_get_duration(void *args);
NTSTATUS media_parser_get_tag(void *args);
NTSTATUS media_parser_seek(void *args);

NTSTATUS media_parser_wow64_connect(void *args);
NTSTATUS media_parser_wow64_push_data(void *args);
NTSTATUS media_parser_wow64_get_current_format(void *args);
NTSTATUS media_parser_wow64_get_codec_format(void *args);
NTSTATUS media_parser_wow64_enable(void *args);
NTSTATUS media_parser_wow64_get_buffer(void *args);
NTSTATUS media_parser_wow64_copy_buffer(void *args);
NTSTATUS media_parser_wow64_get_tag(void *args);

/* prefix is media_parser_, or media_parser_wow64_ for the calls that have pointers. */
#define MEDIA_PARSER_TABLE(prefix) \
    [unix_wg_parser_create] = media_parser_create, \
    [unix_wg_parser_destroy] = media_parser_destroy, \
    [unix_wg_parser_connect] = prefix##connect, \
    [unix_wg_parser_disconnect] = media_parser_disconnect, \
    [unix_wg_parser_get_next_read_offset] = media_parser_get_next_read_offset, \
    [unix_wg_parser_push_data] = prefix##push_data, \
    [unix_wg_parser_get_stream_count] = media_parser_get_stream_count, \
    [unix_wg_parser_get_stream] = media_parser_get_stream, \
    [unix_wg_parser_stream_get_current_format] = prefix##get_current_format, \
    [unix_wg_parser_stream_get_codec_format] = prefix##get_codec_format, \
    [unix_wg_parser_stream_enable] = prefix##enable, \
    [unix_wg_parser_stream_disable] = media_parser_disable, \
    [unix_wg_parser_stream_get_buffer] = prefix##get_buffer, \
    [unix_wg_parser_stream_copy_buffer] = prefix##copy_buffer, \
    [unix_wg_parser_stream_release_buffer] = media_parser_release_buffer, \
    [unix_wg_parser_stream_get_duration] = media_parser_get_duration, \
    [unix_wg_parser_stream_get_tag] = prefix##get_tag, \
    [unix_wg_parser_stream_seek] = media_parser_seek

#endif
