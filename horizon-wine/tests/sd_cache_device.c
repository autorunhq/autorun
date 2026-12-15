/* Host test for the sdmc device wrapper. */
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static int fail_calloc, fail_strdup;

static void *test_calloc( size_t count, size_t size )
{
    if (fail_calloc) { fail_calloc = 0; return NULL; }
    return calloc( count, size );
}

static char *test_strdup( const char *str )
{
    if (fail_strdup) { fail_strdup = 0; return NULL; }
    return strdup( str );
}

#define calloc test_calloc
#define strdup test_strdup
#include "../source/sd_cache.c"
#undef calloc
#undef strdup

struct _reent test_reent;
static char heap;
char *fake_heap_start = &heap, *fake_heap_end = &heap;
const devoptab_t *devoptab_list[2];

static unsigned char data[15 * 1024 * 1024 + 17];
static size_t data_size;
static unsigned int card_reads;
static int fail_open;
static void (*during_write)(void), (*during_read)(void);
struct test_file { off_t pos; int flags; };
static struct test_file reader, writer;

/* Descriptor 5 is the writer's; 6 is another device's. */
__handle *__get_handle( int fd )
{
    static __handle card_handle = { 0, 1, &writer }, other_handle = { 1, 1, &writer };

    return fd == 5 ? &card_handle : fd == 6 ? &other_handle : NULL;
}

int FindDevice( const char *name ) { return strcmp( name, "sdmc:" ) ? -1 : 0; }
void wine_nx_runtime_trace( const char *msg ) { (void)msg; }

static int card_open( struct _reent *r, void *fd, const char *path, int flags, int mode )
{
    struct test_file *file = fd;

    (void)path;
    (void)mode;
    if (fail_open) { r->_errno = EACCES; return -1; }
    file->pos = 0;
    file->flags = flags;
    if (flags & O_TRUNC) data_size = 0;
    return 0;
}

static int card_close( struct _reent *r, void *fd ) { (void)r; (void)fd; return 0; }

static off_t card_seek( struct _reent *r, void *fd, off_t offset, int dir )
{
    struct test_file *file = fd;
    off_t pos = offset + (dir == SEEK_CUR ? file->pos : dir == SEEK_END ? (off_t)data_size : 0);

    if (pos < 0) { r->_errno = EINVAL; return -1; }
    return file->pos = pos;
}

static ssize_t card_read( struct _reent *r, void *fd, char *buf, size_t len )
{
    struct test_file *file = fd;

    card_reads++;
    if (during_read)
    {
        void (*run)(void) = during_read;

        during_read = NULL;
        run();
    }
    if ((file->flags & O_ACCMODE) == O_WRONLY) { r->_errno = EBADF; return -1; }
    if ((size_t)file->pos >= data_size) return 0;
    if (len > data_size - file->pos) len = data_size - file->pos;
    memcpy( buf, data + file->pos, len );
    file->pos += len;
    return len;
}

static ssize_t card_write( struct _reent *r, void *fd, const char *buf, size_t len )
{
    struct test_file *file = fd;

    if ((file->flags & O_ACCMODE) == O_RDONLY) { r->_errno = EBADF; return -1; }
    if (during_write) during_write();
    if (file->flags & O_APPEND) file->pos = data_size;
    assert( file->pos >= 0 && file->pos + len <= sizeof(data) );
    memcpy( data + file->pos, buf, len );
    file->pos += len;
    if ((size_t)file->pos > data_size) data_size = file->pos;
    return len;
}

static int card_fstat( struct _reent *r, void *fd, struct stat *st )
{
    (void)r;
    (void)fd;
    memset( st, 0, sizeof(*st) );
    st->st_size = data_size;
    return 0;
}

static int card_stat( struct _reent *r, const char *path, struct stat *st )
{
    (void)path;
    return card_fstat( r, NULL, st );
}

static const devoptab_t card = {
    .structSize = sizeof(struct test_file),
    .open_r = card_open, .close_r = card_close, .read_r = card_read, .write_r = card_write,
    .seek_r = card_seek, .fstat_r = card_fstat, .stat_r = card_stat,
};

static void reset(void)
{
    size_t i;

    while (sd_cache_files) sd_cache_close( &test_reent, sd_cache_files->key );
    sd_stat_forget_all( &sd_stat_cache );
    assert( !sd_cache_pool.used && !sd_cache_pool.held && !sd_write_buffers );
    sd_cache_pool.max = SD_CACHE_POOL_MIN;
    sd_cache_off = fail_open = 0;
    card_reads = wine_nx_sd_reads = wine_nx_sd_hits = 0;
    sd_cache_settled_at = 0;
    during_write = during_read = NULL;
    data_size = sizeof(data);
    for (i = 0; i < data_size; i++) data[i] = (unsigned char)(i * 37 + (i >> 9));
}

static char read_byte( struct test_file *file )
{
    char value;

    assert( !sd_cache_seek( &test_reent, file, 0, SEEK_SET ) );
    assert( sd_cache_read_file( &test_reent, file, &value, 1 ) == 1 );
    return value;
}

static void test_open_writer(void)
{
    assert( !sd_cache_open( &test_reent, &reader, "sdmc:/other.bin", O_RDONLY, 0 ) );
    assert( read_byte( &reader ) == data[0] && card_reads == 1 );
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/cache.bin", O_RDWR, 0 ) );
    assert( !sd_cache_off );
    assert( read_byte( &reader ) == data[0] && card_reads == 1 );
    assert( read_byte( &writer ) == data[0] && card_reads == 2 );
    assert( read_byte( &writer ) == data[0] && card_reads == 2 );
}

static void test_open_failure(void)
{
    assert( !sd_cache_open( &test_reent, &reader, "sdmc:/cache.bin", O_RDONLY, 0 ) );
    read_byte( &reader );
    fail_open = 1;
    assert( sd_cache_open( &test_reent, &writer, "sdmc:/cache.bin", O_RDWR | O_TRUNC, 0 ) == -1 );
    assert( test_reent._errno == EACCES && !sd_cache_off );
    assert( read_byte( &reader ) == data[0] && card_reads == 1 );
}

static void test_tracking_failure(void)
{
    const int flags[] = { O_RDONLY, O_RDWR, O_RDWR | O_CREAT, O_RDWR | O_TRUNC, O_WRONLY | O_APPEND };
    unsigned int i, allocation;

    for (allocation = 0; allocation < 2; allocation++)
    for (i = 0; i < sizeof(flags) / sizeof(flags[0]); i++)
    {
        reset();
        assert( !sd_cache_open( &test_reent, &reader, "sdmc:/cache.bin", O_RDONLY, 0 ) );
        read_byte( &reader );
        if (allocation) fail_strdup = 1;
        else fail_calloc = 1;
        assert( !sd_cache_open( &test_reent, &writer, "sdmc:/cache.bin", flags[i], 0 ) );
        assert( !sd_cache_find( sd_cache_files, &writer ) );
        assert( sd_cache_off == ((flags[i] & O_ACCMODE) != O_RDONLY) );
        assert( sd_cache_pool.used == (sd_cache_off ? 0 : 1) );
    }
}

static void test_truncate(void)
{
    char byte;

    assert( !sd_cache_open( &test_reent, &reader, "sdmc:/cache.bin", O_RDONLY, 0 ) );
    read_byte( &reader );
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/cache.bin", O_RDWR | O_TRUNC, 0 ) );
    assert( !sd_cache_off );
    assert( !sd_cache_seek( &test_reent, &reader, 0, SEEK_SET ) );
    assert( !sd_cache_read_file( &test_reent, &reader, &byte, 1 ) );
}

static void test_held_write(void)
{
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/cache.bin", O_RDWR | O_CREAT, 0 ) );
    read_byte( &writer );
    assert( !sd_cache_seek( &test_reent, &writer, 0, SEEK_SET ) );
    assert( sd_cache_write_file( &test_reent, &writer, "X", 1 ) == 1 );
    assert( data[0] != 'X' );
    assert( read_byte( &writer ) == 'X' && data[0] == 'X' );
    assert( read_byte( &writer ) == 'X' && card_reads == 2 );
}

static void read_while_writing(void)
{
    struct stat st;

    assert( read_byte( &reader ) == data[0] );
    assert( !sd_cache_stat( &test_reent, "sdmc:/cache.bin", &st ) );
    assert( st.st_size == (off_t)data_size );
}

static void test_shared_write(void)
{
    assert( !sd_cache_open( &test_reent, &reader, "sdmc:/cache.bin", O_RDONLY, 0 ) );
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/CACHE.BIN", O_RDWR | O_CREAT, 0 ) );
    read_byte( &reader );
    during_write = read_while_writing;
    assert( sd_cache_write_file( &test_reent, &writer, "X", 1 ) == 1 );
    during_write = NULL;
    assert( data[0] == 'X' );
    assert( read_byte( &reader ) == 'X' );
}

static void test_append(void)
{
    struct stat st;
    char byte;

    data_size = 1024;
    assert( !sd_cache_open( &test_reent, &reader, "sdmc:/cache.bin", O_RDONLY, 0 ) );
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/cache.bin", O_WRONLY | O_APPEND, 0 ) );
    read_byte( &reader );
    during_write = read_while_writing;
    assert( sd_cache_write_file( &test_reent, &writer, "X", 1 ) == 1 );
    during_write = NULL;
    assert( sd_cache_seek( &test_reent, &reader, 1024, SEEK_SET ) == 1024 );
    assert( sd_cache_read_file( &test_reent, &reader, &byte, 1 ) == 1 && byte == 'X' );
    assert( !sd_cache_stat( &test_reent, "sdmc:/cache.bin", &st ) && st.st_size == 1025 );
}

static void write_text( const char *text )
{
    assert( sd_cache_write_file( &test_reent, &writer, text, strlen( text ) ) == (ssize_t)strlen( text ) );
}

static void write_during_copy(void) { write_text( "held" ); }

static void write_directly_during_copy(void)
{
    static char block[SD_WRITE_DIRECT];

    memset( block, 'd', sizeof(block) );
    assert( sd_cache_write_file( &test_reent, &writer, block, sizeof(block) ) == sizeof(block) );
}

static void copy_during_write(void)
{
    char copy[4];

    assert( wine_nx_sd_copy_open_file( 5, copy, 4 ) && !memcmp( copy, "save", 4 ) );
}

/* A copy has what the program wrote, held back or not, and the program's next
 * write goes where it would have gone without the copy, whichever of the two
 * is under way when the other starts. */
static void test_copy_open_file(void)
{
    static char copy[4 * SD_WRITE_DIRECT];

    data_size = 0;
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/save.bin", O_RDWR | O_CREAT, 0 ) );
    write_text( "save" );
    assert( !data_size );  /* held */
    assert( wine_nx_sd_copy_open_file( 5, copy, 4 ) && !memcmp( copy, "save", 4 ) );
    assert( sd_write_buffers && sd_write_buffers->len == 4 );  /* the window is the writer's still */
    assert( sd_cache_seek( &test_reent, &writer, 0, SEEK_CUR ) == 4 );

    during_read = write_during_copy;
    assert( wine_nx_sd_copy_open_file( 5, copy, 4 ) && !memcmp( copy, "save", 4 ) );
    write_text( "end" );
    assert( sd_cache_seek( &test_reent, &writer, 0, SEEK_CUR ) == 11 );

    during_read = write_directly_during_copy;
    assert( wine_nx_sd_copy_open_file( 5, copy, 11 ) && !memcmp( copy, "saveheldend", 11 ) );
    during_write = copy_during_write;
    write_directly_during_copy();
    during_write = NULL;
    write_text( "last" );
    assert( wine_nx_sd_copy_open_file( 5, copy, 15 ) );
    assert( data_size == 11 + 2 * SD_WRITE_DIRECT + 4 );
    assert( !memcmp( data, "saveheldend", 11 ) && data[11] == 'd' && data[data_size - 5] == 'd' );
    assert( !memcmp( data + data_size - 4, "last", 4 ) );

    /* More than there is, a file that is not on the card, and no such descriptor. */
    assert( sizeof(copy) > data_size && !wine_nx_sd_copy_open_file( 5, copy, sizeof(copy) ) );
    assert( !wine_nx_sd_copy_open_file( 6, copy, 4 ) && !wine_nx_sd_copy_open_file( 7, copy, 4 ) );
    /* A file open only for writing. */
    assert( !sd_cache_close( &test_reent, &writer ) );
    assert( !sd_cache_open( &test_reent, &writer, "sdmc:/save.bin", O_WRONLY, 0 ) );
    assert( !wine_nx_sd_copy_open_file( 5, copy, 4 ) );
}

static void test_tiny_reads(void)
{
    const size_t sizes[] = { 1, 4, 16 };
    unsigned int requests = 0;
    size_t offset = 0;
    char buf[2313];

    assert( !sd_cache_open( &test_reent, &reader, "sdmc:/cache.bin", O_RDWR, 0 ) );
    while (offset < data_size)
    {
        size_t size = requests % 32 == 31 ? sizeof(buf) : sizes[requests % 3];

        if (size > data_size - offset) size = data_size - offset;
        assert( sd_cache_read_file( &test_reent, &reader, buf, size ) == (ssize_t)size );
        assert( !memcmp( buf, data + offset, size ) );
        offset += size;
        requests++;
    }
    printf( "tiny reads: %u requests, %u card reads, %u KiB cached\n",
            requests, card_reads, sd_cache_pool.used * SD_CACHE_CHUNK / 1024 );
    assert( card_reads == (data_size + SD_CACHE_CHUNK - 1) / SD_CACHE_CHUNK );
    assert( sd_cache_pool.used <= SD_CACHE_LINES );
}

int main( int argc, char **argv )
{
    static const struct { const char *name; void (*run)(void); } tests[] = {
        { "open-writer", test_open_writer }, { "open-failure", test_open_failure },
        { "tracking-failure", test_tracking_failure }, { "truncate", test_truncate },
        { "held-write", test_held_write }, { "shared-write", test_shared_write },
        { "append", test_append }, { "copy-open-file", test_copy_open_file }, { "tiny-reads", test_tiny_reads },
    };
    unsigned int i;

    devoptab_list[0] = &card;
    assert( wine_nx_sd_cache_install() );
    for (i = 0; i < sizeof(tests) / sizeof(tests[0]); i++)
    {
        if (argc > 1 && strcmp( argv[1], tests[i].name )) continue;
        reset();
        tests[i].run();
        printf( "%s: passed\n", tests[i].name );
    }
    reset();
    return 0;
}
