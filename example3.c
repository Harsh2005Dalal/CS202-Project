/* example3.c - Demonstrates uninitialized variable detection */

int buggy(int x) {
    int y;
    int result;

    /* y is used before being initialized — Reaching Definitions will catch this */
    result = x + y;

    return result;
}

int constant_heavy(int n) {
    int a;
    int b;
    int c;
    int dead_var;

    /* Constant folding: 10 * 2 → 20 */
    a = 10 * 2;

    /* Constant propagation: a is 20, so b = 20 + 5 = 25 */
    b = a + 5;

    /* Dead assignment: dead_var is never used after this */
    dead_var = 42;

    /* c = b + 1 = 26, then b = b - 1 → b = 24 */
    c = b + 1;
    b = b - 1;

    return c;
}
