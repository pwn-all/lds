;; Never ends: the fuel limit (or, with fuel to spare, the epoch deadline) stops it.
(module
  (func (export "_start") (loop $l (br $l))))
