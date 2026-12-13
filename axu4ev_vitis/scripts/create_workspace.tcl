# Native XSCT, tested with Vitis Classic 2023.1.
set root [file normalize [file join [file dirname [info script]] ..]]
source [file join $root .. scripts vitis_workspace.tcl]
if {[catch {zynqmp_create_workspace axu4ev $root {*}$argv} message options]} {
    puts stderr [dict get $options -errorinfo]
    exit 1
}
exit 0
