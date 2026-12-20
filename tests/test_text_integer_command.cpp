#include "../firmware-s3/main/protocol/text_integer_command.h"
#include <cassert>

int main()
{
    int n = 0, y = 0;
    assert(ParseTextIntegers("cd 60\r\n", "cd", n) && n == 60);
    assert(ParseTextIntegers("mode\t3", "mode", n) && n == 3);
    assert(!ParseTextIntegers("mode 3.5", "mode", n));
    assert(!ParseTextIntegers("cd 1.5", "cd", n));
    assert(!ParseTextIntegers("cd 1e2", "cd", n));
    assert(!ParseTextIntegers("cd 2147483648", "cd", n));
    assert(!ParseTextIntegers("cd 999999999999999999999", "cd", n));
    assert(!ParseTextIntegers("volume 12%", "volume", n));
    assert(!ParseTextIntegers("brightness 5 6", "brightness", n));
    assert(!ParseTextIntegers("b10", "b", n));
    assert(!ParseTextIntegers("cd", "cd", n));
    assert(!ParseTextIntegers("cd  ", "cd", n));
    assert(n == 3);
    assert(ParseTextIntegers("snake -1 0", "snake", n, &y) && n == -1 && y == 0);
    assert(!ParseTextIntegers("snake 1 0.5", "snake", n, &y));
    assert(!ParseTextIntegers("snake 0 1 1", "snake", n, &y));
    assert(n == -1 && y == 0);
}
