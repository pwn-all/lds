;; Imports a function from outside WASI: refused at upload (422 wasm_imports).
(module
  (import "env" "fetch" (func $fetch (param i32) (result i32)))
  (func (export "_start") (drop (call $fetch (i32.const 0)))))
