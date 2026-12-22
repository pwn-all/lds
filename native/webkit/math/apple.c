/*
 * LDS device-lab: functions of Apple's libsystem_m on arm64 whose last bit is not the correctly rounded one, for the LDS
 * math library "apple" (build.sh links this file with CORE-MATH's other functions into lib/lds-math/libapple.so).
 * Apple computes them with one rounding per step (each fused multiply-add is written out here): tan is the quotient of
 * a sine and a cosine of one reduced argument, atan and acos are polynomials, and the inverse hyperbolic functions
 * come from log and log1p. asin, sin, cos, atan2 and cbrt stay CORE-MATH's: Apple's differ from them at some
 * arguments, by one unit in the last place. MIT licence, as the CORE-MATH functions it calls.
 */
#include <math.h>

double cr_cos(double);
double cr_log(double);
double cr_log1p(double);
double cr_sin(double);

static const double ln2 = 0x1.62e42fefa39efp-1;
static const double pio2 = 0x1.921fb54442d18p+0, pio2_lo = 0x1.1a62633145c07p-54;

/* c[0] + c[1] z + ... + c[n-1] z^(n-1) */
static double horner(double z, const double *c, int n)
{
    double v = c[n - 1];
    for (int i = n - 2; i >= 0; i--)
        v = fma(v, z, c[i]);
    return v;
}

double cr_tan(double x)
{
    static const double s[] = {
        -1. / 6, 1. / 120, -1. / 5040, 1. / 362880, -1. / 39916800, 1. / 6227020800, -1. / 1307674368000,
        1. / 355687428096000,
    };
    static const double c[] = {
        -1. / 2, 1. / 24, -1. / 720, 1. / 40320, -1. / 3628800, 1. / 479001600, -1. / 87178291200, 1. / 20922789888000,
    };
    double a = fabs(x);
    if (!isfinite(x))
        return x - x;
    if (a < 0x1p-27)
        return x;
    if (a > 0x1p20)
        return cr_sin(x) / cr_cos(x);
    double n = nearbyint(x / pio2);
    double r = fma(-n, pio2_lo, fma(-n, pio2, x));
    if (n != 0 && fabs(r) < 0x1p-20)  /* the two parts of pi/2 are not enough here */
        return cr_sin(x) / cr_cos(x);
    double z = r * r;
    double sine = fma(r * z, horner(z, s, 8), r), cosine = fma(z, horner(z, c, 8), 1);
    return (long long)n & 1 ? -cosine / sine : sine / cosine;
}

double cr_atan(double x)
{
    static const double p[] = {
        -0x1.5555555555464p-2, 0x1.9999999985cbap-3, -0x1.2492491ffb04cp-3, 0x1.c71c70b056014p-4, -0x1.745d035070a19p-4,
        0x1.3b12be9111d7bp-4, -0x1.1108f182120d0p-4, 0x1.e17b902da6017p-5, -0x1.ad405605171f8p-5, 0x1.7f0c61f544411p-5,
        -0x1.4fa113047b5a6p-5, 0x1.17b6a883dccfep-5, -0x1.a8d63c2ef6496p-6, 0x1.17e48dec51e47p-6, -0x1.2f9608a4795c9p-7,
        0x1.ff30cf8e34378p-9, -0x1.357eaea53c6d8p-10, 0x1.dbab8926f7333p-13, -0x1.5a99a61463bcfp-16,
    };
    double a = fabs(x);
    if (isnan(x) || a < 0x1p-27)
        return x;
    if (a > 0x1p66)
        return copysign(pio2, x);
    double t = a > 1 ? 1 / a : a, z = t * t, w = z * z, even = p[18], odd = p[17];
    for (int i = 16; i >= 0; i -= 2)
        even = fma(even, w, p[i]);
    for (int i = 15; i > 0; i -= 2)
        odd = fma(odd, w, p[i]);
    double q = fma(z, odd, even);
    return copysign(a > 1 ? pio2 - (t + (t * z * q - pio2_lo)) : fma(t * z, q, t), x);
}

double cr_acos(double x)
{
    static const double p[] = {
        0x1.5555555555556p-3, 0x1.3333333332e3fp-4, 0x1.6db6db6e3ef2ap-5, 0x1.f1c71c161367fp-6, 0x1.6e8bb2eeb0d67p-6,
        0x1.1c4d1b8e263a6p-6, 0x1.c9d1feb1c5c77p-7, 0x1.780a18f01e9e3p-7, 0x1.52f5220aca354p-7, 0x1.5fccdbbe50898p-8,
        0x1.20fd81dfcfc0dp-6, -0x1.f28d54214814cp-7, 0x1.db22bd6a7fc91p-6,
    };
    double a = fabs(x);
    if (!(a < 1))
        return x == 1 ? 0 : x == -1 ? 2 * pio2 : (x - x) / (x - x);
    if (a <= 0.5) {
        double z = x * x;
        return pio2 - fma(x * z, horner(z, p, 13), x);
    }
    double z = fma(-0.5, a, 0.5), s = sqrt(z);
    double low = s * z * horner(z, p, 13) + fma(-s, s, z) / (2 * s);  /* with what the square root rounded off */
    if (x > 0)
        return 2 * (s + low);
    double hi = 2 * pio2 - 2 * s;
    return hi + (((2 * pio2 - hi) - 2 * s) - (2 * low - 2 * pio2_lo));
}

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
