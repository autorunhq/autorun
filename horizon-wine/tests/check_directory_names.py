#!/usr/bin/env python3
"""Names in a directory listing, through the code that makes it: the card's
UTF-8 names reach a program as UTF-16, and its mask takes the names Windows'
would. The mask goes through kernelbase's fixup_mask, as FindFirstFileW's does,
then the Horizon server (dlls/ntdll/unix/horizon.c) and Wine's own matching
(dlls/ntdll/unix/file.c)."""
import os
from pathlib import Path
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]


def definition(path, signature):
    source = (root / path).read_text()
    start = source.index(signature)
    return source[start:source.index('\n}', start) + 2] + '\n'


ntdll = 'dlls/ntdll/unix/file.c'
horizon = 'dlls/ntdll/unix/horizon.c'
file_source = (root / ntdll).read_text()
source = r'''
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "ntstatus.h"
#define WIN32_NO_STATUS
#include "winternl.h"
#include "dlls/ntdll/locale_private.h"
#undef towupper
#undef towlower
#undef wcsupr
#undef wcschr
/* ASCII, Latin-1 and Cyrillic are enough here; Wine has the whole table. */
static WCHAR upper( WCHAR c )
{
    if ((c >= 'a' && c <= 'z') || (c >= 0xe0 && c <= 0xfe && c != 0xf7) || (c >= 0x430 && c <= 0x44f)) return c - 0x20;
    return c;
}
static WCHAR lower( WCHAR c ) { WCHAR l = c + 0x20; return upper( l ) == c ? l : c; }
static WCHAR *upper_string( WCHAR *str ) { WCHAR *p; for (p = str; *p; p++) *p = upper( *p ); return str; }
static const WCHAR *find_char( const WCHAR *str, WCHAR c )
{ do if (*str == c) return str; while (*str++); return NULL; }
#define towupper(c) upper(c)
#define towlower(c) lower(c)
#define wcsupr(s) upper_string(s)
#define wcschr(s,c) find_char(s,c)
static int wide_length( const WCHAR *str ) { int n = 0; while (str[n]) n++; return n; }
#define lstrlenW wide_length
#define HeapAlloc(heap,flags,size) malloc(size)
struct horizon_server_object { WCHAR *dir_mask; unsigned int dir_mask_size; };
'''
source += ''.join(line + '\n' for line in file_source.splitlines()
                  if re.match(r'#define (INVALID_NT_CHARS|INVALID_DOS_CHARS)\b', line))
source += 'static const BOOL is_case_sensitive = FALSE;\n'
source += definition(ntdll, 'static inline BOOL is_wildcard(') if 'static inline BOOL is_wildcard(' in file_source else \
    definition(ntdll, 'static BOOL is_wildcard(')
source += definition(ntdll, 'static inline BOOL is_invalid_dos_char(')
source += definition('dlls/ntdll/unix/env.c', 'NTSTATUS WINAPI RtlUTF8ToUnicodeN(')
for name in ('static ULONG hash_short_file_name(', 'static BOOLEAN match_filename_part(', 'static BOOLEAN match_filename(',
             'static BOOLEAN is_legal_8dot3_name(', 'static unsigned int horizon_directory_short_name('):
    source += definition(ntdll, name)
source += 'int horizon_directory_name_matches( const WCHAR *, unsigned int, const WCHAR *, unsigned int );\n'
source += definition(ntdll, 'int horizon_directory_name_matches( const WCHAR *name, unsigned int length, const WCHAR *mask, unsigned int mask_size )\n{')
for name in ('static unsigned int horizon_server_utf16_name_len(', 'static void horizon_server_write_utf16_name(',
             'static int horizon_server_dir_name_matches('):
    source += definition(horizon, name)
source += definition('dlls/kernelbase/file.c', 'static WCHAR *fixup_mask(')
source += r'''
/* What FindFirstFileW( mask ) says of a file on the card. */
static int found( const WCHAR *mask, const char *name )
{
    struct horizon_server_object object;
    int ret;

    object.dir_mask = fixup_mask( mask );
    object.dir_mask_size = wide_length( object.dir_mask ) * sizeof(WCHAR);
    ret = horizon_server_dir_name_matches( &object, name );
    free( object.dir_mask );
    return ret;
}

static void listed( const char *name, const WCHAR *expected )
{
    unsigned char buffer[512];
    unsigned int size = horizon_server_utf16_name_len( name );

    assert( size == wide_length( expected ) * sizeof(WCHAR) );
    horizon_server_write_utf16_name( buffer, name );
    assert( !memcmp( buffer, expected, size ) );
}

int main( void )
{
    struct horizon_server_object everything = { NULL, 0 };
    char long_name[256];

    listed( "save.dat", u"save.dat" );
    listed( "Café.ini", u"Café.ini" );
    listed( "Загрузки", u"Загрузки" );
    listed( "セーブ🎮.sav", u"セーブ🎮.sav" );
    listed( "", u"" );
    assert( !horizon_server_utf16_name_len( NULL ) );

    assert( horizon_server_dir_name_matches( &everything, "Игра.exe" ) );
    assert( found( u"*", "Игра.exe" ) && found( u"*.*", "Игра.exe" ) && found( u"*.*", "README" ) );
    assert( found( u"*.exe", "Игра.EXE" ) && !found( u"*.exe", "Игра.dat" ) );
    assert( found( u"игра.exe", "Игра.exe" ) && found( u"CAFÉ*", "Café.ini" ) );
    assert( !found( u"Игра?.exe", "Игры.exe" ) && found( u"Игр?.exe", "Игры.exe" ) );

    /* ? takes a missing character before a dot or the end, and *. a name without an extension. */
    assert( found( u"save??.dat", "save1.dat" ) && found( u"save??.dat", "save12.dat" ) );
    assert( !found( u"save??.dat", "save123.dat" ) && found( u"save?", "save" ) );
    assert( found( u"*.", "README" ) && !found( u"*.", "read.me" ) );
    assert( found( u"data.*", "data" ) && found( u"a*b*.c", "aXbY.c" ) && !found( u"a*b*.c", "aX.c" ) );

    /* The short name counts too, as on a Windows drive that has them. */
    assert( found( u"*.htm", "index.html" ) && !found( u"*.htm", "index.ht" ) );
    /* Nor is a name of the greatest length cut. */
    memset( long_name, 'a', 255 );
    long_name[255] = 0;
    assert( found( u"a*a", long_name ) && !found( u"a*.b", long_name ) );
    puts( "directory names: UTF-8 names listed and matched, Windows' wildcards and short names passed" );
    return 0;
}
'''
with tempfile.TemporaryDirectory() as directory:
    test = Path(directory) / 'directory_names'
    subprocess.run([os.environ.get('CC', 'cc'), '-std=gnu11', '-fshort-wchar', '-fsanitize=address,undefined', '-fno-builtin',
                    '-D__WINESRC__', '-DWINE_UNIX_LIB', '-I', str(root / 'include'), '-I', str(root),
                    '-x', 'c', '-', '-o', str(test)], input=source, text=True, check=True)
    subprocess.run([str(test)], check=True)
