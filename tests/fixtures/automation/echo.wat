;; Echo: {"result": <stdin>}. Reads all of stdin (up to 127 KiB) and writes it back inside {"result": ...}.
(module
  (import "wasi_snapshot_preview1" "fd_read" (func $fd_read (param i32 i32 i32 i32) (result i32)))
  (import "wasi_snapshot_preview1" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 2)
  (data (i32.const 0) "{\"result\":")
  (data (i32.const 16) "}")
  ;; iovec at 32 (ptr, len), count at 48, input at 1024
  (func $write (param $ptr i32) (param $len i32)
    (i32.store (i32.const 32) (local.get $ptr))
    (i32.store (i32.const 36) (local.get $len))
    (drop (call $fd_write (i32.const 1) (i32.const 32) (i32.const 1) (i32.const 48))))
  (func (export "_start") (local $n i32) (local $total i32)
    (block $done
      (loop $more
        (i32.store (i32.const 32) (i32.add (i32.const 1024) (local.get $total)))
        (i32.store (i32.const 36) (i32.sub (i32.const 130048) (local.get $total)))
        (br_if $done (call $fd_read (i32.const 0) (i32.const 32) (i32.const 1) (i32.const 48)))
        (local.set $n (i32.load (i32.const 48)))
        (br_if $done (i32.eqz (local.get $n)))
        (local.set $total (i32.add (local.get $total) (local.get $n)))
        (br $more)))
    (call $write (i32.const 0) (i32.const 10))
    (call $write (i32.const 1024) (local.get $total))
    (call $write (i32.const 16) (i32.const 1))))
