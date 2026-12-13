# Run a managed Vivado implementation and export the AXU4EV bitstream/XSA.
# Arguments: project|bitstream [config-dir [target-dir [project-name]]].
set mode [lindex $argv 0]
if {$mode ni {project bitstream}} { error "Expected project or bitstream" }
if {[llength $argv] > 4} { error "Expected project|bitstream ?config-dir? ?target-dir? ?project-name?" }
lassign [lrange $argv 1 end] config_dir target_dir project_name
source [file join [file dirname [info script]] project_lib.tcl]
lassign [::zynqmp::target $target_dir $project_name] target_dir project_name
if {$mode ne "bitstream" || ![::zynqmp::reuse_project axu4ev $target_dir $project_name]} {
    lassign [::axu4ev::initialize $config_dir [expr {[llength $argv] == 1}] $target_dir $project_name] root out contract
}
if {$mode eq "bitstream" && $target_dir ne ""} {
    ::zynqmp::build_exported_project $::axu4ev::template_root [file join $target_dir vivado] axu4ev_system
} elseif {$mode eq "bitstream"} {
    launch_runs synth_1 -jobs 4
    wait_on_run synth_1
    launch_runs impl_1 -to_step write_bitstream -jobs 4
    wait_on_run impl_1
    set run_dir [get_property DIRECTORY [get_runs impl_1]]
    set run_bit [file join $run_dir axu4ev_system_wrapper.bit]
    if {![file isfile $run_bit]} { error "Implementation did not produce $run_bit" }
    set bit [file join $out axu4ev_system.bit]
    file copy -force $run_bit $bit
    set xsa [file join $out axu4ev_system.xsa]
    write_hw_platform -fixed -include_bit -force -file $xsa
    set publish [file join $root export]
    file mkdir $publish
    file copy -force $bit [file join $publish axu4ev_system.bit]
    file copy -force $xsa [file join $publish axu4ev_system.xsa]
    ::zynqmp::copy_contract axu4ev $contract $publish $cfg(CONFIG_ID)
    puts "AXU4EV_BITSTREAM_OK: $bit"
    puts "AXU4EV_XSA_OK: $xsa"
    puts "AXU4EV_EXPORT_OK: $publish"
}
close_project
