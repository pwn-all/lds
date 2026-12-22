"""Read arithmetic results from wasm memory without converting NaNs to JS numbers."""

from tests.integration.test_webkit_safari27 import identity
from tests.integration.test_webkit_safari_apis import needs_webkit, page, url  # noqa: F401
from tests.integration.test_webkit_safari_gpu import BOTH

pytestmark = needs_webkit

ARITHMETIC = """
async function run() {
    const errors = [];
    const simd = op => [253, op & 127 | 128, op >> 7];
    for (const wide of [false, true]) {
        const width = wide ? 8 : 4, bits = width * 8, lanes = 16 / width;
        const sign = 1n << BigInt(bits-1), quiet = 1n << BigInt(wide ? 51 : 22);
        const one = wide ? 0x3ff0000000000000n : 0x3f800000n;
        const inf = wide ? 0x7ff0000000000000n : 0x7f800000n;
        const nan = inf | quiet, neg = sign | nan, a = nan | 17n, b = neg | 33n, sn = inf | 9n;
        const bytes = x => Array.from({length:width}, (_,i)=>Number(x >> BigInt(8*i) & 255n));
        function check(name, vector, op, cases) {
            for (const constant of [false,true]) {
                const rows = cases.map(([expected,...args],i) => {
                    const row = Array.from({length:vector ? lanes : 1}, (_,j)=>cases[(i+j)%cases.length]);
                    const body = [0,65,48];
                    const inputs = args.map((_,k)=>row.flatMap(r=>bytes(r[k+1])));
                    for (const [k,input] of inputs.entries())
                        body.push(...(constant ? [...(vector ? [253,12] : [wide?68:67]),...input] :
                            [65,k*16,...(vector ? [253,0] : [wide?43:42]),0,0]));
                    body.push(...op,...(vector ? [253,11] : [wide?57:56]),0,0,11);
                    return {inputs, body, want:row.flatMap(r=>bytes(r[0]))};
                });
                for (const [i,{inputs,body,want}] of rows.entries()) {
                    if (!constant && i) continue;
                    const code = [0,97,115,109,1,0,0,0,1,4,1,96,0,0,3,2,1,0,5,3,1,0,1,
                        7,9,2,1,102,0,0,1,109,2,0,10,body.length+2,1,body.length,...body];
                    const {f,m} = new WebAssembly.Instance(new WebAssembly.Module(new Uint8Array(code))).exports;
                    const mem = new Uint8Array(m.buffer);
                    for (const n of [1,1000,75000]) {
                        for (let j=1;j<n;j++) f();
                        for (const r of constant ? [rows[i]] : rows) {
                            r.inputs.forEach((x,k)=>mem.set(x,k*16));
                            f();
                            const got = mem.slice(48,48+r.want.length);
                            if (r.want.some((x,k)=>got[k]!==x) && errors.length < 15)
                                errors.push([name,bits,vector,constant,n,r.inputs,r.want,Array.from(got)]);
                        }
                    }
                }
            }
        }
        for (const vector of [false,true]) {
            for (const [i,name] of ['sqrt','add','sub','mul','div'].entries()) {
                const op = vector ? simd((wide?0xef:0xe3)+i) : [(wide?159:145)+i];
                const invalid = [[sign|one],[inf,inf|sign],[inf,inf],[inf,0n],[0n,0n]][i];
                const cases = [[nan,...invalid]];
                if (!i) cases.push([neg,neg],[sn|quiet,sn],[one,one]);
                else cases.push([neg,neg,one],[neg,one,neg],[a,a,b],[sn|quiet,a,sn],[a,a,one]);
                check(name,vector,op,cases);
            }
        }
        for (const minimum of [true,false]) {
            const cases = [[a,a,b],[b,b,a],[sn|quiet,b,sn],[neg,neg,one],[minimum?sign:0n,0n,sign],
                [minimum?one:inf,one,inf]];
            check('strict',true,simd((wide?0xf4:0xe8)+Number(!minimum)),cases);
            check('relaxed',true,simd((wide?0x10f:0x10d)+Number(!minimum)),cases);
            check('minmax',false,[(wide?164:150)+Number(!minimum)],cases);
        }
        for (const negative of [false,true]) {
            const op = simd((wide?0x107:0x105)+Number(negative));
            const step = one+1n, residual = wide ? 0x3970000000000000n : 0x28800000n;
            check('fma',true,op,[[nan,inf,0n,one],[neg,neg,one,one],[a,b,b,a],[sn|quiet,b,sn,a],
                [negative ? sign|residual : residual,step,step,(negative?0n:sign)|(one+2n)]]);
        }
    }
    // IPInt uses the pairwise ARM fallback. Apple silicon JITs use SDOT.
    const body = [0,65,48,65,0,253,0,0,0,65,16,253,0,0,0,65,32,253,0,0,0,...simd(0x113),253,11,0,0,11];
    const bytes = [0,97,115,109,1,0,0,0,1,4,1,96,0,0,3,2,1,0,5,3,1,0,1,
        7,9,2,1,102,0,0,1,109,2,0,10,body.length+2,1,body.length,...body];
    const {f,m} = new WebAssembly.Instance(new WebAssembly.Module(new Uint8Array(bytes))).exports;
    new Uint8Array(m.buffer).fill(128,0,32);
    const out = new Int32Array(m.buffer,48,4);
    f();
    const cold = Array.from(out);
    for (let i=0;i<150000;i++) f();
    if (!cold.every(x=>x===-65536) || !out.every(x=>x===65536)) errors.push(['dot',cold,Array.from(out)]);
    return errors;
}
"""


def test_arm_arithmetic(url):  # noqa: F811
    assert page(url, ARITHMETIC + BOTH, device=identity()) == [[], []]
