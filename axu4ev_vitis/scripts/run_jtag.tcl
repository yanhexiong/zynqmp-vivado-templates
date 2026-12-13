# Native XSCT entry point. The caller verifies build hashes before downloading.
source [file join [file dirname [info script]] .. .. scripts vitis_jtag.tcl]
if {[catch {zynqmp_run_jtag axu4ev {*}$argv} message options]} {
    puts stderr [dict get $options -errorinfo]
    exit 1
}
exit 0
