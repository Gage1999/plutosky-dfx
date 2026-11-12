###############################################################################
## Synthesizes one reconfigurable module out of context
## Usage: vivado -mode batch -source rm_synth.tcl -tclargs
##          <out_dir> <top> <build_id_hex> <source>...
###############################################################################

source [file join [file dirname [info script]] dfx_common.tcl]

set out_dir [lindex $argv 0]
set top [lindex $argv 1]
set build_id [lindex $argv 2]
set sources [lrange $argv 3 end]

file mkdir $out_dir
read_verilog $sources
synth_design -mode out_of_context -top $top -part $dfx_part -generic BUILD_ID=32'h$build_id
report_utilization -file $out_dir/utilization-synth.rpt
write_checkpoint -force $out_dir/synth.dcp
