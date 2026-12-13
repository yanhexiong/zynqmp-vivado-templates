# Shared XSCT workspace creation and hardware refresh.
proc zynqmp_vitis_names {board platform app elf} {
    if {$platform eq ""} { set platform "${board}_platform" }
    if {$app eq ""} { set app "${board}_diagnostics" }
    if {$elf eq ""} { set elf "${app}.elf" }
    if {![regexp {^[A-Za-z][A-Za-z0-9_]*$} $platform] ||
        ![regexp {^[A-Za-z][A-Za-z0-9_]*$} $app] ||
        ![regexp {^[A-Za-z][A-Za-z0-9_]*\.elf$} $elf] ||
        [string equal -nocase $platform $app]} {
        error "Invalid Vitis platform, application or ELF name."
    }
    return [list $platform $app $elf]
}

proc zynqmp_create_workspace {board root args} {
    if {[llength $args] ni {2 3 6 7}} {
        error "Usage: create_workspace.tcl <hw-dir> <workspace> ?src-dir ?platform app elf ?xsa-name???"
    }
    lassign $args hw ws src platform app elf_name xsa_name
    lassign [zynqmp_vitis_names $board $platform $app $elf_name] platform app elf_name
    set hw [file normalize $hw]
    set ws [file normalize $ws]
    set custom_src [expr {$src ne ""}]
    if {!$custom_src} { set src [file join $root src] }
    set src [file normalize $src]
    if {$xsa_name eq ""} { set xsa_name "${board}_system.xsa" }
    set xsa [file join $hw $xsa_name]
    set app_root [file join $ws $app]
    set app_src [file join $app_root src]
    if {![file isfile $xsa]} { error "Missing hardware specification: $xsa" }
    if {![file isfile [file join $src lscript.ld]]} { error "Missing lscript.ld in source directory: $src" }
    if {$custom_src && ($src eq $app_src || [string first "$app_src/" "$src/"] == 0)} {
        error "The project source directory must be outside the generated app source tree."
    }

    setws $ws
    if {![file exists [file join $ws $platform platform.spr]]} {
        puts "XSCT platform create -name $platform -hw $xsa"
        platform create -name $platform -hw $xsa
        domain create -name standalone_a53 -os standalone -proc psu_cortexa53_0
    } else {
        platform active $platform
        platform clean
        puts "XSCT platform config -updatehw $xsa"
        platform config -updatehw $xsa
    }
    domain active standalone_a53
    bsp config stdin psu_uart_0
    bsp config stdout psu_uart_0
    platform write
    platform generate

    if {![file exists [file join $app_root .project]]} {
        app create -name $app -platform $platform -domain standalone_a53 -template {Empty Application(C)}
        app config -name $app -add compiler-misc {-Wall -Wextra -Werror=implicit-function-declaration}
    }
    if {$custom_src} {
        # The generated workspace mirrors the project's editable vitis/src directory.
        file delete -force $app_src
        file copy $src $app_src
    } else {
        foreach source [glob -nocomplain -directory $src *] { file copy -force $source $app_src }
        file copy -force [file join $hw "${board}_config.h"] $app_src
    }
    app config -name $app build-config debug
    app config -name $app linker-script [file join $app_src lscript.ld]
    app clean -name $app
    app build -name $app
    set built_elf [file join $app_root Debug "${app}.elf"]
    if {![file isfile $built_elf]} { error "XSCT did not produce $built_elf" }
    set elf [file join $app_root Debug $elf_name]
    if {$elf ne $built_elf} { file copy -force $built_elf $elf }
    puts "[string toupper $board]_VITIS_BUILD_OK: $elf"
}
