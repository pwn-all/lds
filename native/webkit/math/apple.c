/*
 * LDS device-lab: functions of Apple's libsystem_m on arm64 whose last bit is not the correctly rounded one, for the LDS
 * math library "apple" (build.sh links this file with CORE-MATH's other functions into lib/lds-math/libapple.so).
 * Apple computes them with one rounding per step (each fused multiply-add is written out here): sin and cos are
 * polynomials of the argument reduced by two parts of pi/2, tan is their quotient without the second part, acos is
 * pi/2 less asin below 0.4, atan is one polynomial, and the inverse hyperbolic functions come from log and log1p.
 * asin, atan2 and cbrt, acos from 0.4 and atan just above 1 stay CORE-MATH's: Apple's differ from them at some arguments,
 * by one unit in the last place. The cosine's coefficients are fdlibm's. MIT licence, as the CORE-MATH functions it calls.
 */
#include <math.h>

/* CORE-MATH's own, renamed by build.sh: what this file does not compute itself */
double core_acos(double);
double core_atan(double);
double core_cos(double);
double core_sin(double);
double cr_asin(double);
double cr_log(double);
double cr_log1p(double);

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

/* sin(r) = r + r z s(z) and cos(r) = 1 + z c(z), z = r * r, up to pi/4 */
static double sine_part(double z)
{
    static const double s[] = {
        -0x1.5555555555549p-3, 0x1.111111110f8d0p-7, -0x1.a01a019c173bcp-13, 0x1.71de357b27731p-19,
        -0x1.ae5e68b86a9cbp-26, 0x1.5d93cc1a2fc8ap-33,
    };
    return z * horner(z, s, 6);
}

static double cosine(double z)
{
    static const double c[] = {
        -0x1p-1, 0x1.555555555554cp-5, -0x1.6c16c16c15177p-10, 0x1.a01a019cb159p-16, -0x1.27e4f809c52adp-22,
        0x1.1ee9ebdb4b1c4p-29, -0x1.8fae9be8838d4p-37,
    };
    return fma(z, horner(z, c, 7), 1);
}

/* x less n halves of pi as r + t; false where two parts of pi/2 are not enough */
static int reduce(double x, long long *n, double *r, double *t)
{
    double q = nearbyint(x * 0x1.45f306dc9c883p-1);
    double e = fma(-q, pio2, x);
    *n = (long long)q;
    *r = fma(-q, pio2_lo, e);
    *t = (e - *r) - q * pio2_lo;
    return fabs(*r) >= 0x1p-20;
}

/* the sine (quarter 0) or the cosine (quarter 1) of r + t, and quarters 2 and 3 with the other sign */
static double quarter(long long n, double r, double t)
{
    double z = r * r;
    double v = n & 1 ? cosine(fma(r, r, 2 * r * t)) : r + fma(sine_part(z), r, t);
    return n & 2 ? -v : v;
}

double cr_sin(double x)
{
    double a = fabs(x), r, t;
    long long n;
    if (!(a <= 0x1p20))
        return core_sin(x);
    if (a < 0x1p-26)
        return x;
    if (a <= pio2 / 2)
        return fma(sine_part(x * x), x, x);
    return reduce(x, &n, &r, &t) ? quarter(n, r, t) : core_sin(x);
}

double cr_cos(double x)
{
    double a = fabs(x), r, t;
    long long n;
    if (!(a <= 0x1p20))
        return core_cos(x);
    if (a <= pio2 / 2)
        return cosine(x * x);
    return reduce(x, &n, &r, &t) ? quarter(n + 1, r, t) : core_cos(x);
}

double cr_tan(double x)
{
    double a = fabs(x), r = x, t;
    long long n = 0;
    if (!isfinite(x))
        return x - x;
    if (a < 0x1p-27)
        return x;
    if (a > 0x1p20 || (a > pio2 / 2 && !reduce(x, &n, &r, &t)))
        return core_sin(x) / core_cos(x);
    double z = r * r, s = fma(sine_part(z), r, r), c = cosine(z);
    return n & 1 ? -c / s : s / c;
}

double cr_atan(double x)
{
    static const double p[] = {
        -0x1.5555555555526p-2, 0x1.999999999554dp-3, -0x1.249249237e274p-3, 0x1.c71c717f9551cp-4, -0x1.745d11ab005a3p-4,
        0x1.3b1366769b7fdp-4, -0x1.110e5021f9c54p-4, 0x1.e1bb9b5c0734fp-5, -0x1.ae5e454c7b1cp-5, 0x1.82da47cb17d63p-5,
        -0x1.59a29d08a18fdp-5, 0x1.2c2bb293775ecp-5, -0x1.e9f2044ba4f3ap-6, 0x1.683359a61b123p-6, -0x1.c77ebcd790f24p-7,
        0x1.d7a1df67ff113p-8, -0x1.7a226f407ec87p-9, 0x1.b3db1192449a5p-11, -0x1.3f1b9717ecc96p-13, 0x1.bbc3f13e4eb8bp-17,
    };
    double a = fabs(x);
    if (!(a <= 1 || (a > 1.4375 && a < 0x1p66)))
        return core_atan(x);
    if (a < 0x1p-27)
        return x;
    double t = a > 1 ? 1 / a : a, z = t * t, q = z * horner(z, p, 20);
    if (a <= 1)
        return copysign(fma(q, t, t), x);
    double rest = -fma(t, a, -1) / a;  /* what the reciprocal rounded off */
    return copysign(pio2 - (t + (t * q - pio2_lo + rest)), x);
}

double cr_acos(double x)
{
    return fabs(x) < 0.4 ? pio2 - cr_asin(x) : core_acos(x);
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
