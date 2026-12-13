# Source in Vivado with the project open after completing Generate Bitstream.
apply {{design} {
    set project [current_project -quiet]
    set project_dir [file normalize [file dirname [info script]]]
    if {$project eq "" || [file normalize [get_property DIRECTORY $project]] ne $project_dir} {
        error "Open the Vivado project in $project_dir before exporting its hardware."
    }
    set run [get_runs impl_1]
    set bit [file join [get_property DIRECTORY $run] "[get_property TOP [get_filesets sources_1]].bit"]
    if {[get_property NEEDS_REFRESH $run] || ![file isfile $bit] ||
        ![string match {write_bitstream Complete*} [get_property STATUS $run]]} {
        error "Generate the project's current bitstream in impl_1 before exporting hardware."
    }
    set hw [file normalize [file join $project_dir .. hw]]
    set staging [file join $hw ".vivado-export-[pid]"]
    file mkdir $staging
    set code [catch {
        set xsa [file join $staging "${design}.xsa"]
        write_hw_platform -fixed -include_bit -force -file $xsa
        file copy -force $bit [file join $staging "${design}.bit"]
        file rename -force [file join $staging "${design}.bit"] [file join $hw "${design}.bit"]
        file rename -force $xsa [file join $hw "${design}.xsa"]
    } result options]
    file delete -force $staging
    if {$code != 0} { return -options $options $result }
    puts "ZYNQMP_HW_EXPORT_OK: [file join $hw ${design}.xsa]"
}} @DESIGN@
