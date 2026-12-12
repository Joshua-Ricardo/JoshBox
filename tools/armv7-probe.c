/* Compile-only probe for the ARMv7 hard-float calling convention. */
float fetch_armv7_probe(float left, float right)
{
    return left + right;
}
