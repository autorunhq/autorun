#!/usr/bin/env python3
"""Compare the in-process server's copies of Wine's server protocol with the protocol.

dlls/ntdll/unix/horizon.c has its own numbers and layouts for the requests it
answers. One that differs from include/wine/server_protocol.h reads or writes
the wrong fields, and nothing says so when it is built.
"""
from pathlib import Path
import re
import subprocess
import tempfile

root = Path(__file__).resolve().parents[2]
protocol = (root / 'include/wine/server_protocol.h').read_text()
server = (root / 'dlls/ntdll/unix/horizon.c').read_text()


def structs(source, prefix=''):
    """Every `struct <prefix>NAME_request/_reply { ... };` at the start of a line."""
    found = {}
    for match in re.finditer(rf'^struct {prefix}(\w+_(?:request|reply))\n\{{\n(.*?)^\}};', source, re.M | re.S):
        found[match[1]] = match[0]
    return found


def fields(text):
    """The names of the plain fields of a struct, without unions and inner structs."""
    body = text[text.index('{') + 1:text.rindex('}')]
    body = re.sub(r'/\*.*?\*/', '', body, flags=re.S)
    if '{' in body: return []
    names = [re.search(r'(\w+)\s*(?:\[[^\]]*\]\s*)*$', line.strip())[1]
             for line in body.split(';') if line.strip()]
    return [name for name in names if not name.startswith('__pad') and name not in ('header', '__header')]


enum = re.search(r'^enum request\n\{(.*?)REQ_NB_REQUESTS', protocol, re.M | re.S)[1]
numbers = {name.upper(): i for i, name in enumerate(re.findall(r'REQ_(\w+)', enum))}
ours = {name: int(value) for name, value in re.findall(r'^#define HORIZON_REQ_(\w+) (\d+)$', server, re.M)}
assert len(ours) > 100
wrong = [f'HORIZON_REQ_{name} is {value}, REQ_{name.lower()} is {numbers.get(name)}'
         for name, value in ours.items() if numbers.get(name) != value]

theirs = structs(protocol)
copies = structs(server, 'horizon_')
pairs = [name for name in copies if name in theirs]
assert 'set_hook_request' in pairs and 'get_process_info_reply' in pairs and len(pairs) > 100, len(pairs)

checks = []
for name in pairs:
    checks.append(f'    same( "{name}", "size", sizeof(struct horizon_{name}), sizeof(struct {name}) );')
    for field in sorted(set(fields(copies[name])) & set(fields(theirs[name]))):
        checks.append(f'    same( "{name}", "{field}", offsetof(struct horizon_{name}, {field}), '
                      f'offsetof(struct {name}, {field}) );')
        checks.append(f'    same( "{name}", "size of {field}", sizeof(((struct horizon_{name} *)0)->{field}), '
                      f'sizeof(((struct {name} *)0)->{field}) );')

# The structs use others of the server's own: take those first, what they use before them.
helpers = {match[1]: match[0] for match in
           re.finditer(r'^((?:struct|union) horizon_\w+)\n\{\n.*?^\};', server, re.M | re.S)}
needed = []


def need(text, name=None):
    for used in re.findall(r'(?:struct|union) horizon_\w+', text):
        if used != name and used in helpers and helpers[used] not in needed: need(helpers[used], used)
    if name: needed.append(text)


for name in pairs: need(copies[name], f'struct horizon_{name}')

program = '''
#include <stddef.h>
#include <stdio.h>
#include "windef.h"
#include "winbase.h"
#include "winternl.h"
#include "wine/server_protocol.h"
''' + '\n'.join(needed) + '''
static int bad;
static void same( const char *name, const char *what, size_t ours, size_t theirs )
{
    if (ours == theirs) return;
    printf( "%s: %s is %zu, the protocol has %zu\\n", name, what, ours, theirs );
    bad = 1;
}
int main(void)
{
''' + '\n'.join(checks) + '''
    return bad;
}
'''

with tempfile.TemporaryDirectory(prefix='horizon-wine-layouts-') as tmp:
    source, binary = Path(tmp) / 'test.c', Path(tmp) / 'test'
    source.write_text(program)
    subprocess.run(['cc', '-w', '-D__WINESRC__', '-DWINE_UNIX_LIB', '-I', str(root / 'include'),
                    str(source), '-o', str(binary)], check=True)
    result = subprocess.run([str(binary)], capture_output=True, text=True)
wrong += result.stdout.splitlines()
assert not wrong and not result.returncode, '\n' + '\n'.join(wrong)
print(f'server layouts: {len(ours)} request numbers and {len(pairs)} structures match the protocol')
