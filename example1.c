/* example1.c - Demonstrates constant folding + propagation + dead code */

int compute(int n) {
    int x = 2;
    int y;

    /* Constant Folding: 3 + 5 will be folded to 8 */
    x = 3 + 5;

    /* Constant Propagation: x is 8, so x * 2 → 8 * 2 → 16 */
    y = x * 2;

    /* Dead assignment: z is assigned but never used */
    int z;
    z = 99;

    /* Only y is returned — z's assignment is dead */
    return y;
}

int add(int a, int b) {
    int result;
    result = a + b;
    return result;
}
