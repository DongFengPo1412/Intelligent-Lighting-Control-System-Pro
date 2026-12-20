#pragma once

#include <ctype.h>
#include <errno.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>

// Parse the whole command. Never execute the integer prefix of a fraction.
inline bool ParseTextIntegers(const char* text, const char* verb, int& first, int* second = nullptr)
{
    const size_t length = strlen(verb);
    if (!text || strncmp(text, verb, length) != 0) return false;
    const char* cursor = text + length;
    auto read_number = [&cursor](int& value) {
        if (!isspace(static_cast<unsigned char>(*cursor))) return false;
        char* end = nullptr;
        errno = 0;
        const long parsed = strtol(cursor, &end, 10);
        if (end == cursor || errno == ERANGE || parsed < INT_MIN || parsed > INT_MAX) return false;
        value = static_cast<int>(parsed);
        cursor = end;
        return true;
    };

    int a = 0, b = 0;
    if (!read_number(a) || (second && !read_number(b))) return false;
    while (isspace(static_cast<unsigned char>(*cursor))) ++cursor;
    if (*cursor) return false;
    first = a;
    if (second) *second = b;
    return true;
}
