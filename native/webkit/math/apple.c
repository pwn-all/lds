/*
 * LDS device-lab: the inverse hyperbolic functions of Apple's libsystem_m on arm64, for the LDS math library "apple"
 * (build.sh links this file with CORE-MATH's other functions into lib/lds-math/libapple.so). Apple computes them from
 * log and log1p with one rounding per step (fused multiply-add where the compiler contracts), so their last bit differs
 * from the correctly rounded value. MIT licence, as the CORE-MATH functions it calls.
 */
#include <math.h>

double cr_log(double);
double cr_log1p(double);

static const double ln2 = 0x1.62e42fefa39efp-1;

double cr_acosh(double x)
{
    if (!(x > 1))
        return x == 1 ? 0 : (x - x) / (x - x);
    if (isinf(x))
        return x;
    if (x > 0x1p28)
        return cr_log(x) + ln2;
    if (x > 2)
        return cr_log(2 * x - 1 / (x + sqrt(x * x - 1)));
    double t = x - 1;
    return cr_log1p(t + sqrt(2 * t + t * t));
}

double cr_asinh(double x)
{
    double a = fabs(x);
    if (!isfinite(x) || a < 0x1p-28)
        return x;
    double r;
    if (a > 0x1p28)
        r = cr_log(a) + ln2;
    else if (a > 2)
        r = cr_log(2 * a + 1 / (sqrt(a * a + 1) + a));
    else
        r = cr_log1p(fma(a, a / (1 + sqrt(1 + a * a)), a));
    return copysign(r, x);
}

double cr_atanh(double x)
{
    double a = fabs(x);
    if (isnan(x))
        return x;
    if (a > 1)
        return (x - x) / (x - x);
    if (a == 1)
        return copysign(INFINITY, x);
    if (a < 0x1p-28)
        return x;
    return copysign(0.5 * cr_log1p(2 * a / (1 - a)), x);
}
