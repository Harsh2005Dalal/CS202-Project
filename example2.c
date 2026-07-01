/* example2.c - Demonstrates if/else, while loop, and unreachable code */

int max(int a, int b) {
    int result;
    if (a > b) {
        result = a;
    } else {
        result = b;
    }
    int x;
    int y;
    int z;
    return result;
    
}

int sum_to_n(int n) {
    int sum;
    int i;
    sum = 0;
    i = 1;
    while (i <= n) {
        sum = sum + i;
        i = i + 1;
    }
    return sum;
}

int factorial(int n) {
    int result;
    int i;
    result = 1;
    for (i = 1; i <= n; i = i + 1) {
        result = result * i;
    }
    return result;
}
