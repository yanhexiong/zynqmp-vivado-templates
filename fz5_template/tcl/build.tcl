# Optional full-build entry. Initialization is shared with init_project.tcl.
# Arguments: project|bitstream [config-dir [target-dir [project-name]]].
set mode [lindex $argv 0]
if {$mode ni {project bitstream}} { error "Expected project or bitstream" }
if {[llength $argv] > 4} { error "Expected project|bitstream ?config-dir? ?target-dir? ?project-name?" }
lassign [lrange $argv 1 end] config_dir target_dir project_name
source [file join [file dirname [info script]] project_lib.tcl]
lassign [::zynqmp::target $target_dir $project_name] target_dir project_name
if {$mode ne "bitstream" || ![::zynqmp::reuse_project fz5 $target_dir $project_name]} {
    lassign [::fz5::initialize $config_dir [expr {[llength $argv] == 1}] $target_dir $project_name] root out contract_dir
}
if {$mode eq "bitstream"} {
    if {$target_dir ne ""} {
        ::zynqmp::build_exported_project $::fz5::template_root [file join $target_dir vivado] fz5_system
    } else {
        synth_design -top fz5_system_wrapper -part $cfg(PART)
        opt_design
        place_design
        route_design
        source [file join $root tcl export_routed.tcl]
        fz5_export_routed $root $out $contract_dir
    }
}
close_project
