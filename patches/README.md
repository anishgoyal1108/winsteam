# Compatibility patches

`reapply-wineland-patches.sh` discovers `[0-9][0-9]-*.sh` here in filename
order. Each module receives `apply` or `check` followed by the installed Proton
directory, owns its payload under `data/`, and must be safe to run repeatedly.

The Wine payload implements
[`nanomatters/wine-wineland#2`](https://github.com/nanomatters/wine-wineland/pull/2)
at commits `043c70099bc` and `f231fff7fdc`. The libraries were built from that
branch for `cachyos-wineland-11.0-20260713.1-slr`; the module deliberately
rejects other releases because Wine internal ABIs are not stable between
builds. The generic x86-64 build is also valid in the x86-64-v3 and wow64
release layouts.

The PR names one new status and flag in the existing server wire structures;
it adds no request or structure field. The protocol-version handshake lives in
`ntdll.so` and `wineserver`, so those two files intentionally remain the
matching originals from the installed release while the patched driver pair
continues to use the unchanged wire layout.

`source/` keeps the corresponding upstream source submissions for the older
Proton and DXVK work. Setup applies their runtime forms from `data/` because
the compatibility tool is installed as a prebuilt release rather than built
from source on the user's machine.
