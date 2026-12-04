;; Tries to open etc/passwd from fd 3 (the first preopened directory, if there were one): "denied" or "opened".
(module
  (import "wasi_snapshot_preview1" "path_open"
    (func $open (param i32 i32 i32 i32 i32 i64 i64 i32 i32) (result i32)))
  (import "wasi_snapshot_preview1" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 1)
  (data (i32.const 0) "etc/passwd")
  (data (i32.const 64) "{\"result\":\"denied\"}")
  (data (i32.const 128) "{\"result\":\"opened\"}")
  (func (export "_start")
    (i32.store (i32.const 512)
      (select (i32.const 64) (i32.const 128)
        (call $open (i32.const 3) (i32.const 0) (i32.const 0) (i32.const 10) (i32.const 0)
                    (i64.const 2) (i64.const 0) (i32.const 0) (i32.const 256))))
    (i32.store (i32.const 516) (i32.const 19))
    (drop (call $fd_write (i32.const 1) (i32.const 512) (i32.const 1) (i32.const 520)))))
