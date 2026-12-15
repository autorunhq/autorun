/*
 * The languages a Switch can be set to, and the Windows locale a program runs
 * under for each: its language, and the code page of programs without Unicode.
 *
 * A program follows the console unless its settings name a language
 * (language=ja-JP): a Japanese game without Unicode needs code page 932
 * whatever the console speaks, and a game with no files for the console's
 * language may want another.
 */
#ifndef WINE_NX_CONSOLE_LANGUAGE_H
#define WINE_NX_CONSOLE_LANGUAGE_H

#include <string.h>
#include <strings.h>

struct console_language
{
    const char *label;
    const char *locale;    /* Windows locale, as saved in a program's settings */
    const char *codes[2];  /* the console's language codes (setGetSystemLanguage) */
};

/* Entry 0 is the console's own language. */
static const struct console_language console_languages[] =
{
    { "Console language", NULL, { NULL } },
    { "English (US)", "en-US", { "en-US" } },
    { "English (UK)", "en-GB", { "en-GB" } },
    { "German", "de-DE", { "de" } },
    { "Spanish (Spain)", "es-ES", { "es" } },
    { "Spanish (Latin America)", "es-MX", { "es-419" } },
    { "French (France)", "fr-FR", { "fr" } },
    { "French (Canada)", "fr-CA", { "fr-CA" } },
    { "Italian", "it-IT", { "it" } },
    { "Dutch", "nl-NL", { "nl" } },
    { "Portuguese (Portugal)", "pt-PT", { "pt" } },
    { "Portuguese (Brazil)", "pt-BR", { "pt-BR" } },
    { "Russian", "ru-RU", { "ru" } },
    { "Japanese", "ja-JP", { "ja" } },
    { "Korean", "ko-KR", { "ko" } },
    { "Chinese (Simplified)", "zh-CN", { "zh-Hans", "zh-CN" } },
    { "Chinese (Traditional)", "zh-TW", { "zh-Hant", "zh-TW" } },
};

enum { CONSOLE_LANGUAGE_COUNT = sizeof(console_languages) / sizeof(console_languages[0]) };

/* The language a program's settings name; 0, the console's, for one not listed. */
static inline int console_language_find( const char *locale )
{
    int i;

    for (i = 1; i < CONSOLE_LANGUAGE_COUNT; i++)
        if (!strcasecmp( locale, console_languages[i].locale )) return i;
    return 0;
}

/* The locale for a language of the list, or for the console's language code
 * when it is 0. A code this list does not have, from a later firmware, is US
 * English. */
static inline const char *console_language_locale( int language, const char *code )
{
    int i, j;

    if (language > 0 && language < CONSOLE_LANGUAGE_COUNT) return console_languages[language].locale;
    for (i = 1; i < CONSOLE_LANGUAGE_COUNT; i++)
        for (j = 0; j < 2; j++)
            if (console_languages[i].codes[j] && !strcmp( code, console_languages[i].codes[j] ))
                return console_languages[i].locale;
    return "en-US";
}

#endif
