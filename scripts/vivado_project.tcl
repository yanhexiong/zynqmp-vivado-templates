# Shared by the board project libraries. Exported designs keep their own files.
namespace eval ::zynqmp {}

proc ::zynqmp::check_version {} {
    set current_ver [version -short]
    if {$current_ver eq "2023.1"} { return }
    if {[info exists ::env(ZYNQMP_STRICT_VERSION)] && $::env(ZYNQMP_STRICT_VERSION) eq "1"} {
        error "Validated toolchain is Vivado 2023.1 (running $current_ver with ZYNQMP_STRICT_VERSION=1)."
    }
    puts "WARNING: Validated toolchain is Vivado 2023.1; continuing with Vivado $current_ver."
}

proc ::zynqmp::target {target_dir project_name} {
    if {$target_dir eq "" && [info exists ::env(ZYNQMP_PROJECT_DIR)]} {
        set target_dir $::env(ZYNQMP_PROJECT_DIR)
    }
    if {$target_dir eq ""} { return [list "" ""] }
    set target_dir [file normalize $target_dir]
    if {$project_name eq "" && [info exists ::env(ZYNQMP_PROJECT_NAME)]} {
        set project_name $::env(ZYNQMP_PROJECT_NAME)
    }
    if {$project_name eq ""} {
        regsub -all {[^a-zA-Z0-9_.-]+} [file tail $target_dir] _ project_name
        set project_name [string trim $project_name .-]
    }
    if {![regexp {^[a-zA-Z0-9_][a-zA-Z0-9_.-]*$} $project_name] ||
        [string index $project_name end] eq "." ||
        [regexp -nocase {^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)} $project_name]} {
        error "Invalid Vivado project name: $project_name"
    }
    return [list $target_dir $project_name]
}

proc ::zynqmp::copy_contract {board config_dir contract_dir config_id} {
    file mkdir $contract_dir
    foreach name [list config.json config.tcl "${board}_config.h" "${board}-memory.dtsi"] {
        set input [file normalize [file join $config_dir $name]]
        set output [file normalize [file join $contract_dir $name]]
        if {$input ne $output} { file copy -force $input $output }
    }
    set stream [open [file join $contract_dir config_id.txt] w]
    puts $stream $config_id
    close $stream
}

proc ::zynqmp::write_exporter {root project_dir design} {
    set input [open [file join $root .. scripts export_hw.tcl] r]
    set body [read $input]
    close $input
    set output [open [file join $project_dir export_hw.tcl] w]
    puts $output [string map [list @DESIGN@ $design] $body]
    close $output
}

proc ::zynqmp::reuse_project {board target_dir project_name} {
    if {$target_dir eq ""} { return 0 }
    set project_dir [file join $target_dir vivado]
    set xpr [file join $project_dir "${project_name}.xpr"]
    if {![file isfile $xpr] ||
        ![file isfile [file join $project_dir export_hw.tcl]] ||
        ![file isfile [file join $target_dir hw "${board}_pre_synth.xsa"]]} {
        return 0
    }
    ::zynqmp::check_version
    open_project $xpr
    return 1
}

proc ::zynqmp::build_exported_project {root project_dir design} {
    # Rebuild if the bitstream is missing or PL edits have invalidated the current run.
    set run [get_runs impl_1]
    set bit [file join [get_property DIRECTORY $run] "[get_property TOP [get_filesets sources_1]].bit"]
    if {[get_property NEEDS_REFRESH $run] || ![file isfile $bit] ||
        ![string match {write_bitstream Complete*} [get_property STATUS $run]]} {
        reset_run impl_1
        reset_run synth_1
        launch_runs synth_1 -jobs 4
        wait_on_run synth_1
        launch_runs impl_1 -to_step write_bitstream -jobs 4
        wait_on_run impl_1
    } else {
        puts "Using the up-to-date Vivado implementation: $bit"
    }
    ::zynqmp::write_exporter $root $project_dir $design
    source [file join $project_dir export_hw.tcl]
}
