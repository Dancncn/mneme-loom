# PicoRV32

The unmodified `picorv32.v` and `COPYING` files come from
[YosysHQ/picorv32 at ef203c2](https://github.com/YosysHQ/picorv32/tree/ef203c2b0a3fb793280f5114941416c425c5b461).
The upstream project is no longer under active development. This copy pins
the simulation baseline and can be built without network access.

The [ISC license](COPYING) applies to the upstream files. Mneme Loom uses the
native memory interface of the `picorv32` module in [loom_soc.sv](../../rtl/loom_soc.sv).
