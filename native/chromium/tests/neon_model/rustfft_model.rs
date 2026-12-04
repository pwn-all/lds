// Every AArch64 intrinsic of RustFFT's model (rustfft-v6/src/lds_neon/lds_a64.rs, patch 0034) on edge values and
// pseudo-random inputs, for x86-64; rustfft_model_ref.c does the same with the compiler's <arm_neon.h> for AArch64
// (run under qemu-aarch64). Prints "<intrinsic> <hash>" lines; the two outputs must be identical. A lane has at most
// one NaN operand: which of two NaNs FADD, FMUL or FMLA returns is the operand order the compiler gives a commutative
// operation, which the compiled code decides on the device too.
//   rustc --edition=2021 -O rustfft_model.rs, with the model copied next to it as lds_a64.rs (run.sh does both)
#![allow(non_camel_case_types, dead_code, clippy::all, static_mut_refs)]

mod lds_a64;
use lds_a64::*;

static mut STATE: u64 = 0x243f6a8885a308d3;
fn rand() -> u32 {
    unsafe {
        STATE ^= STATE >> 12;
        STATE ^= STATE << 25;
        STATE ^= STATE >> 27;
        (STATE.wrapping_mul(0x2545f4914f6cdd1d) >> 32) as u32
    }
}
fn rand64() -> u64 {
    ((rand() as u64) << 32) | rand() as u64
}

struct Hash(u64);
impl Hash {
    fn add<T>(&mut self, v: &T) {
        let b = unsafe { std::slice::from_raw_parts(v as *const T as *const u8, std::mem::size_of::<T>()) };
        for x in b {
            self.0 = (self.0 ^ *x as u64).wrapping_mul(1099511628211);
        }
    }
}

const F32_EDGE: [u32; 24] = [
    0x00000000, 0x80000000, 0x00000001, 0x80000001, 0x007fffff, 0x00800000, 0x3f800000, 0xbf800000, 0x3f7fffff,
    0x7f7fffff, 0xff7fffff, 0x7f800000, 0xff800000, 0x7fc00000, 0xffc00000, 0x7f800001, 0xff800001, 0x7fa00000,
    0x3f000000, 0x33800000, 0x4b000000, 0x0c000000, 0x40490fdb, 0xc0490fdb,
];
const F64_EDGE: [u64; 20] = [
    0, 0x8000000000000000, 1, 0x8000000000000001, 0x000fffffffffffff, 0x0010000000000000, 0x3ff0000000000000,
    0xbff0000000000000, 0x7fefffffffffffff, 0x7ff0000000000000, 0xfff0000000000000, 0x7ff8000000000000,
    0xfff8000000000000, 0x7ff0000000000001, 0xfff4000000000000, 0x3fe0000000000000, 0x3ca0000000000000,
    0x4330000000000000, 0x400921fb54442d18, 0x3fe6a09e667f3bcd,
];

fn f32s() -> Vec<f32> {
    let mut v: Vec<f32> = F32_EDGE.iter().map(|u| f32::from_bits(*u)).collect();
    for _ in 0..3000 {
        v.push(f32::from_bits(rand()));
    }
    for _ in 0..3000 {
        v.push(rand() as i32 as f32 / 268435456.0);
    }
    v
}
fn f64s() -> Vec<f64> {
    let mut v: Vec<f64> = F64_EDGE.iter().map(|u| f64::from_bits(*u)).collect();
    for _ in 0..3000 {
        v.push(f64::from_bits(rand64()));
    }
    for _ in 0..3000 {
        v.push(rand64() as i64 as f64 / 1152921504606846976.0);
    }
    v
}

// at most one NaN among a lane's operands (see the top)
fn one_nan32(x: &mut [f32]) {
    if x.iter().filter(|v| v.is_nan()).count() > 1 {
        let mut first = true;
        for v in x.iter_mut() {
            if v.is_nan() {
                if !first {
                    *v = 1.5;
                }
                first = false;
            }
        }
    }
}
fn one_nan64(x: &mut [f64]) {
    if x.iter().filter(|v| v.is_nan()).count() > 1 {
        let mut first = true;
        for v in x.iter_mut() {
            if v.is_nan() {
                if !first {
                    *v = 1.5;
                }
                first = false;
            }
        }
    }
}

fn q32(v: &[f32], i: usize) -> float32x4_t {
    let n = v.len();
    float32x4_t([v[i % n], v[(i * 7 + 1) % n], v[(i * 13 + 2) % n], v[(i * 3 + 3) % n]])
}
fn q64(v: &[f64], i: usize) -> float64x2_t {
    let n = v.len();
    float64x2_t([v[i % n], v[(i * 11 + 5) % n]])
}

// (a, b, c) triples: every edge value against every other, then random ones; lanes made one-NaN.
fn triples32() -> Vec<[float32x4_t; 3]> {
    let v = f32s();
    let mut out = Vec::new();
    for i in 0..24 {
        for j in 0..24 {
            out.push([float32x4_t([v[i]; 4]), float32x4_t([v[j], v[(j + 5) % 24], v[(j + 9) % 24], v[i]]),
                      float32x4_t([v[(i + j) % 24], v[j], v[(i * j) % 24], v[(j + 1) % 24]])]);
        }
    }
    for i in 0..v.len() / 4 {
        out.push([q32(&v, i * 4), q32(&v, i * 5 + 17), q32(&v, i * 9 + 31)]);
    }
    for t in out.iter_mut() {
        for l in 0..4 {
            let mut x = [t[0].0[l], t[1].0[l], t[2].0[l]];
            one_nan32(&mut x);
            t[0].0[l] = x[0];
            t[1].0[l] = x[1];
            t[2].0[l] = x[2];
        }
    }
    out
}
fn triples64() -> Vec<[float64x2_t; 3]> {
    let v = f64s();
    let mut out = Vec::new();
    for i in 0..20 {
        for j in 0..20 {
            out.push([float64x2_t([v[i]; 2]), float64x2_t([v[j], v[(j + 7) % 20]]),
                      float64x2_t([v[(i + j) % 20], v[(i * j + 3) % 20]])]);
        }
    }
    for i in 0..v.len() / 2 {
        out.push([q64(&v, i * 2), q64(&v, i * 3 + 13), q64(&v, i * 7 + 29)]);
    }
    for t in out.iter_mut() {
        // the lane forms read c's other lane too: one NaN over both lanes of c and the lane's a and b
        for l in 0..2 {
            let mut x = [t[0].0[l], t[1].0[l], t[2].0[0], t[2].0[1]];
            one_nan64(&mut x);
            t[0].0[l] = x[0];
            t[1].0[l] = x[1];
            t[2].0 = [x[2], x[3]];
        }
    }
    out
}

macro_rules! run {
    ($name:expr, $ts:expr, |$a:ident, $b:ident, $c:ident| $body:expr) => {{
        let mut h = Hash(1469598103934665603);
        for t in $ts.iter() {
            let ($a, $b, $c) = (t[0], t[1], t[2]);
            let r = unsafe { $body };
            h.add(&r);
        }
        println!("{} {:016x}", $name, h.0);
    }};
}

fn main() {
    let t32 = triples32();
    let t64 = triples64();
    run!("vaddq_f32", t32, |a, b, _c| vaddq_f32(a, b));
    run!("vsubq_f32", t32, |a, b, _c| vsubq_f32(a, b));
    run!("vmulq_f32", t32, |a, b, _c| vmulq_f32(a, b));
    run!("vfmaq_f32", t32, |a, b, c| vfmaq_f32(a, b, c));
    run!("vnegq_f32", t32, |a, _b, _c| vnegq_f32(a));
    run!("vadd_f32", t32, |a, b, _c| vadd_f32(vget_low_f32(a), vget_high_f32(b)));
    run!("vsub_f32", t32, |a, b, _c| vsub_f32(vget_high_f32(a), vget_low_f32(b)));
    run!("vneg_f32", t32, |a, _b, _c| vneg_f32(vget_high_f32(a)));
    run!("vcombine_f32", t32, |a, b, _c| vcombine_f32(vget_high_f32(a), vget_low_f32(b)));
    run!("vrev64q_f32", t32, |a, _b, _c| vrev64q_f32(a));
    run!("vtrn1q_f32", t32, |a, b, _c| vtrn1q_f32(a, b));
    run!("vtrn2q_f32", t32, |a, b, _c| vtrn2q_f32(a, b));
    run!("vmovq_n_f32", t32, |a, _b, _c| vmovq_n_f32(a.0[2]));
    run!("veorq_u32", t32, |a, b, _c| veorq_u32(vreinterpretq_u32_f32(a), vreinterpretq_u32_f32(b)));
    run!("veor_vrev64_u32", t32, |a, b, _c| vreinterpret_f32_u32(veor_u32(
        vrev64_u32(vreinterpret_u32_f32(vget_high_f32(a))), vreinterpret_u32_f32(vget_low_f32(b)))));
    run!("vld1_vst1", t32, |a, _b, _c| {
        let mut buf = [0f32; 7];
        vst1q_f32(buf.as_mut_ptr().add(1), a);
        vst1_f32(buf.as_mut_ptr().add(5), vld1_f32(buf.as_ptr().add(2)));
        vld1q_f32(buf.as_ptr().add(3))
    });
    run!("vld1q_lane_dup_u64", t32, |a, b, _c| {
        let src = vreinterpretq_u64_f32(a);
        let x = vreinterpretq_u64_f32(b).0[1];
        let lane = vld1q_lane_u64::<0>(&x as *const u64, src);
        veorq_u64(lane, vld1q_dup_u64(&x as *const u64))
    });
    run!("vaddq_f64", t64, |a, b, _c| vaddq_f64(a, b));
    run!("vsubq_f64", t64, |a, b, _c| vsubq_f64(a, b));
    run!("vmulq_f64", t64, |a, b, _c| vmulq_f64(a, b));
    run!("vfmaq_f64", t64, |a, b, c| vfmaq_f64(a, b, c));
    run!("vnegq_f64", t64, |a, _b, _c| vnegq_f64(a));
    run!("vmulq_laneq_f64", t64, |a, _b, c| vmulq_laneq_f64::<0>(a, c));
    run!("vfmaq_laneq_f64", t64, |a, b, c| vfmaq_laneq_f64::<1>(a, b, c));
    run!("vneg_vcombine_f64", t64, |a, b, _c| vcombine_f64(vneg_f64(vget_high_f64(a)), vget_low_f64(b)));
    run!("vtrn1q_f64", t64, |a, b, _c| vtrn1q_f64(a, b));
    run!("vtrn2q_f64", t64, |a, b, _c| vtrn2q_f64(a, b));
    run!("vmovq_n_f64", t64, |a, _b, _c| vmovq_n_f64(a.0[1]));
    run!("vld1q_vst1q_f64", t64, |a, _b, _c| {
        let mut buf = [0f64; 4];
        vst1q_f64(buf.as_mut_ptr().add(1), a);
        vreinterpretq_f32_f64(vld1q_f64(buf.as_ptr().add(1)))
    });
    run!("vreinterpret_f64", t64, |a, _b, _c| vreinterpretq_f64_u64(vreinterpretq_u64_f64(a)));
}
