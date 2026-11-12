###############################################################################
## Implements the static design with its boot-time RM in the partition, writes
## the full and partial bitstreams, then locks the static part as the
## checkpoint every other RM is implemented against
## Usage: vivado -mode batch -source static_impl.tcl -tclargs
##          <project.xpr> <out_dir> <rm_name> <rm_synth.dcp> <rm_out_dir>
###############################################################################

source [file join [file dirname [info script]] dfx_common.tcl]

set project [lindex $argv 0]
set out_dir [lindex $argv 1]
set rm_name [lindex $argv 2]
set rm_dcp [lindex $argv 3]
set rm_out_dir [lindex $argv 4]

file mkdir $out_dir
file mkdir $rm_out_dir

open_project -read_only $project
open_run synth_1 -name synth_1

# the placeholder's contents go: only its ports define the partition
update_design -cell $dfx_rp_cell -black_box
set_property HD.RECONFIGURABLE true [get_cells $dfx_rp_cell]
read_checkpoint -cell $dfx_rp_cell $rm_dcp
read_xdc [file join [file dirname [info script]] pblock_rm.xdc]
set_property BITSTREAM.GENERAL.COMPRESS TRUE [current_design]

dfx_implement $out_dir/reports
source $::env(ADI_HDL_DIR)/library/axi_ad9361/axi_ad9361_delay.tcl
file rename -force axi_ad9361_delay.log $out_dir/reports/axi_ad9361_delay.log

write_checkpoint -force $out_dir/config_routed.dcp
write_bitstream -force -no_partial_bitfile $out_dir/system_top.bit
write_bitstream -force -cell $dfx_rp_cell $rm_out_dir/${rm_name}_partial.bit

update_design -cell $dfx_rp_cell -black_box
lock_design -level routing
write_checkpoint -force $out_dir/static_locked.dcp
