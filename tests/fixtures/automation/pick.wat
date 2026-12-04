;; Reads the page text from stdin, finds "labelled <Word>" and proposes a click on the button named <Word>:
;; {"vars":{"choice":"<Word>"},"result":"<Word>","steps":[{"type":"click","target":{"role":"button","exact":true,
;; "name":"<Word>"}}]}, or {"error":...} when the page has no such sentence.
(module
  (import "wasi_snapshot_preview1" "fd_read" (func $fd_read (param i32 i32 i32 i32) (result i32)))
  (import "wasi_snapshot_preview1" "fd_write" (func $fd_write (param i32 i32 i32 i32) (result i32)))
  (memory (export "memory") 4)
  (data (i32.const 0) "labelled ")
  (data (i32.const 16) "{\"vars\":{\"choice\":\"")
  (data (i32.const 48) "\"},\"result\":\"")
  (data (i32.const 64) "\",\"steps\":[{\"type\":\"click\",\"target\":{\"role\":\"button\",\"exact\":true,\"name\":\"")
  (data (i32.const 160) "\"}}]}")
  (data (i32.const 176) "{\"error\":\"no labelled button on the page\"}")
  ;; iovec at 512 (ptr, len), count at 528, input at 65536 (up to 192 KiB)
  (func $write (param $ptr i32) (param $len i32)
    (i32.store (i32.const 512) (local.get $ptr))
    (i32.store (i32.const 516) (local.get $len))
    (drop (call $fd_write (i32.const 1) (i32.const 512) (i32.const 1) (i32.const 528))))
  (func $alpha (param $c i32) (result i32)
    (i32.lt_u (i32.sub (i32.or (local.get $c) (i32.const 32)) (i32.const 97)) (i32.const 26)))
  ;; the offset just after the needle in [base, base+len), or -1
  (func $find (param $base i32) (param $len i32) (result i32) (local $i i32) (local $j i32)
    (block $none
      (loop $outer
        (br_if $none (i32.gt_u (i32.add (local.get $i) (i32.const 9)) (local.get $len)))
        (local.set $j (i32.const 0))
        (block $differs
          (loop $inner
            (br_if $differs
              (i32.ne (i32.load8_u (i32.add (local.get $base) (i32.add (local.get $i) (local.get $j))))
                      (i32.load8_u (local.get $j))))
            (local.set $j (i32.add (local.get $j) (i32.const 1)))
            (br_if $inner (i32.lt_u (local.get $j) (i32.const 9))))
          (return (i32.add (local.get $base) (i32.add (local.get $i) (i32.const 9)))))
        (local.set $i (i32.add (local.get $i) (i32.const 1)))
        (br $outer)))
    (i32.const -1))
  (func (export "_start") (local $n i32) (local $total i32) (local $word i32) (local $wlen i32)
    (block $done
      (loop $more
        (i32.store (i32.const 512) (i32.add (i32.const 65536) (local.get $total)))
        (i32.store (i32.const 516) (i32.sub (i32.const 196608) (local.get $total)))
        (br_if $done (call $fd_read (i32.const 0) (i32.const 512) (i32.const 1) (i32.const 528)))
        (local.set $n (i32.load (i32.const 528)))
        (br_if $done (i32.eqz (local.get $n)))
        (local.set $total (i32.add (local.get $total) (local.get $n)))
        (br $more)))
    (local.set $word (call $find (i32.const 65536) (local.get $total)))
    (if (i32.ne (local.get $word) (i32.const -1))
      (then
        (block $end
          (loop $letters
            (br_if $end (i32.ge_u (i32.add (local.get $word) (local.get $wlen))
                                  (i32.add (i32.const 65536) (local.get $total))))
            (br_if $end (i32.eqz (call $alpha (i32.load8_u (i32.add (local.get $word) (local.get $wlen))))))
            (local.set $wlen (i32.add (local.get $wlen) (i32.const 1)))
            (br $letters)))))
    (if (i32.eqz (local.get $wlen))
      (then (call $write (i32.const 176) (i32.const 42)) (return)))
    (call $write (i32.const 16) (i32.const 19))
    (call $write (local.get $word) (local.get $wlen))
    (call $write (i32.const 48) (i32.const 13))
    (call $write (local.get $word) (local.get $wlen))
    (call $write (i32.const 64) (i32.const 74))
    (call $write (local.get $word) (local.get $wlen))
    (call $write (i32.const 160) (i32.const 5))))
