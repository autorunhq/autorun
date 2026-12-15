#!/usr/bin/env python3
"""Run ntdll's init_locale (dlls/ntdll/unix/env.c) for every language the
console can be set to and every one a program's settings can name, against the
real locale.nls: the locale must exist, and the code pages of programs without
Unicode must be among the files Autorun ships."""
import os
from pathlib import Path
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
source = (root / 'dlls/ntdll/unix/env.c').read_text()


def cut(start, end='\n}\n'):
    first = source.index(start)
    return source[first:source.index(end, first) + len(end)]


fixture = r'''
#include <assert.h>
#include <fcntl.h>
#include <locale.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "ntstatus.h"
#define WIN32_NO_STATUS
#include "windef.h"
#include "winbase.h"
#include "winnls.h"
#include "winternl.h"
#include "locale_private.h"
#include "console_language.h"

#define __SWITCH__
static const char *data_dir;
static LCID user_lcid, system_lcid;
static LANGID user_ui_language;
static char system_locale[LOCALE_NAME_MAX_LENGTH], user_locale[LOCALE_NAME_MAX_LENGTH];
static const char *chosen;

const char *wine_nx_windows_locale(void) __attribute__((weak));
const char *wine_nx_windows_locale(void) { return chosen; }

static void ascii_to_unicode( WCHAR *dst, const char *src, size_t len )
{
    while (len--) *dst++ = (unsigned char)*src++;
}

static void *read_nls_file( const char *name )
{
    char path[4096];
    struct stat st;
    void *data;
    int fd;

    snprintf( path, sizeof(path), "%s/%s", data_dir, name );
    fd = open( path, O_RDONLY );
    assert( fd != -1 && !fstat( fd, &st ) );
    data = malloc( st.st_size );
    assert( data && read( fd, data, st.st_size ) == st.st_size );
    close( fd );
    return data;
}
''' + cut('static BOOL unix_to_win_locale(') + cut('static const NLS_LOCALE_DATA *get_win_locale(') \
    + cut('static void init_locale(void)\n') + r'''
static void have_codepage( UINT codepage )
{
    char path[4096];

    snprintf( path, sizeof(path), "%s/c_%03u.nls", data_dir, codepage );
    assert( !access( path, R_OK ) );
}

static const NLS_LOCALE_DATA *start( const char *locale )
{
    static struct locale_nls_header *header;
    const NLS_LOCALE_HEADER *table;
    const NLS_LOCALE_DATA *data;

    system_locale[0] = user_locale[0] = 0;
    system_lcid = user_lcid = user_ui_language = 0;
    chosen = locale;
    init_locale();
    assert( !strcmp( system_locale, locale ) && !strcmp( user_locale, locale ) );  /* not cut to a parent */
    assert( system_lcid && system_lcid == user_lcid && user_ui_language == LANGIDFROMLCID(user_lcid) );

    if (!header) header = read_nls_file( "locale.nls" );
    table = (const NLS_LOCALE_HEADER *)((char *)header + header->locales);
    data = get_win_locale( table, locale );
    assert( data && data->idefaultlanguage == system_lcid );
    have_codepage( data->idefaultansicodepage );
    have_codepage( data->idefaultcodepage );
    have_codepage( data->idefaultmaccodepage );
    return data;
}

int main( int argc, char **argv )
{
    /* What setGetSystemLanguage can return, and the ANSI code page it needs. */
    static const struct { const char *code, *locale; UINT acp; } codes[] =
    {
        { "ja", "ja-JP", 932 }, { "en-US", "en-US", 1252 }, { "fr", "fr-FR", 1252 }, { "de", "de-DE", 1252 },
        { "it", "it-IT", 1252 }, { "es", "es-ES", 1252 }, { "zh-CN", "zh-CN", 936 }, { "ko", "ko-KR", 949 },
        { "nl", "nl-NL", 1252 }, { "pt", "pt-PT", 1252 }, { "ru", "ru-RU", 1251 }, { "zh-TW", "zh-TW", 950 },
        { "en-GB", "en-GB", 1252 }, { "fr-CA", "fr-CA", 1252 }, { "es-419", "es-MX", 1252 },
        { "zh-Hans", "zh-CN", 936 }, { "zh-Hant", "zh-TW", 950 }, { "pt-BR", "pt-BR", 1252 },
        { "", "en-US", 1252 }, { "xx", "en-US", 1252 }, { "j", "en-US", 1252 },
    };
    unsigned int i;

    assert( argc == 2 );
    data_dir = argv[1];
    unsetenv( "LC_ALL" );
    unsetenv( "LC_CTYPE" );
    unsetenv( "LC_MESSAGES" );
    unsetenv( "LANG" );
    for (i = 0; i < ARRAY_SIZE(codes); i++)
    {
        const char *locale = console_language_locale( 0, codes[i].code );

        assert( !strcmp( locale, codes[i].locale ) );
        assert( start( locale )->idefaultansicodepage == codes[i].acp );
    }
    for (i = 1; i < CONSOLE_LANGUAGE_COUNT; i++)
    {
        const char *locale = console_language_locale( i, "fr" );

        assert( locale == console_languages[i].locale && console_language_find( locale ) == (int)i );
        start( locale );
    }
    assert( !console_language_find( "" ) && !console_language_find( "ja" ) );
    printf( "Console language: %u codes and %d languages start with their own locale and code pages\n",
            (unsigned int)ARRAY_SIZE(codes), CONSOLE_LANGUAGE_COUNT - 1 );
    return 0;
}
'''

with tempfile.TemporaryDirectory() as temp:
    temp = Path(temp)
    (temp / 'check.c').write_text(fixture)
    subprocess.run([os.environ.get('CC', 'clang'), '-std=gnu11', '-fms-extensions', '-Wall', '-Wno-unused-function',
                    '-fsanitize=address,undefined', '-D__WINESRC__', '-D_WIN64', '-DWINE_UNIX_LIB',
                    '-I', str(root / 'include'), '-I', str(root / 'dlls/ntdll'), '-I', str(root / 'horizon-wine/source'),
                    str(temp / 'check.c'), '-o', str(temp / 'check')], check=True)
    subprocess.run([str(temp / 'check'), str(root / 'nls')], check=True)
