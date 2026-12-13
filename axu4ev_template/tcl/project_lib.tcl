# Vivado project initialization from generated config.tcl. No Python dispatch.
namespace eval ::axu4ev {
    variable template_root [file normalize [file join [file dirname [info script]] ..]]
}
source [file join $::axu4ev::template_root tcl config_io.tcl]
source [file join $::axu4ev::template_root .. scripts vivado_project.tcl]

proc ::axu4ev::initialize {{config_dir ""} {snapshot 1} {target_dir ""} {project_name ""}} {
    variable template_root
    global cfg
    set root $template_root
    ::zynqmp::check_version
    lassign [::zynqmp::target $target_dir $project_name] target_dir project_name
    if {$config_dir eq "" && $target_dir ne "" && [file isfile [file join $target_dir config config.tcl]]} {
        set config_dir [file join $target_dir config]
    }
    if {$config_dir eq ""} { set config_dir [file join $root generated] }
    set config_dir [::axu4ev::load_configuration $config_dir $root]
    if {$target_dir ne ""} {
        set out [file join $target_dir hw]
        set project_dir [file join $target_dir vivado]
        set contract $out
    } else {
        set out [file join $root build [string range $cfg(CONFIG_ID) 0 11]]
        set project_dir [file join $out project]
        set project_name axu4ev
        set contract [file join $out contract]
    }
    ::zynqmp::copy_contract axu4ev $config_dir $contract $cfg(CONFIG_ID)

    create_project -force $project_name $project_dir -part $cfg(PART)
    set_property target_language Verilog [current_project]
    set_property simulator_language Mixed [current_project]
    source [file join $root board ps_config.tcl]
    source [file join $root tcl create_bd.tcl]
    set bd [get_files */axu4ev_system.bd]
    set_property SYNTH_CHECKPOINT_MODE None $bd
    generate_target all $bd
    set wrapper [make_wrapper -files $bd -top]
    add_files -norecurse $wrapper
    if {$cfg(PL_UART)} {
        set xdc [file join $root constraints axu4ev_uart.xdc]
        if {$target_dir ne ""} {
            import_files -fileset constrs_1 -norecurse $xdc
        } else {
            add_files -fileset constrs_1 $xdc
        }
    }
    set_property top axu4ev_system_wrapper [current_fileset]
    update_compile_order -fileset sources_1

    if {$target_dir ne ""} {
        ::zynqmp::write_exporter $root $project_dir axu4ev_system
    } else {
        set bd_snapshot [file join $root bd]
        if {!$snapshot} { set bd_snapshot [file join $out bd] }
        file mkdir $bd_snapshot
        file copy -force $bd [file join $bd_snapshot axu4ev_system.bd]
        file copy -force [lindex $wrapper 0] [file join $bd_snapshot axu4ev_system_wrapper.v]
        write_bd_tcl -force [file join $bd_snapshot axu4ev_system.tcl]
    }
    write_hw_platform -fixed -force -file [file join $out axu4ev_pre_synth.xsa]
    puts "AXU4EV_PROJECT_OK: [file join $project_dir ${project_name}.xpr]"
    return [list $root $out $contract]
}
