###############################################################################
## Implements one RM against the locked static checkpoint, checks it against
## the static build's own configuration and writes its partial bitstream
## Usage: vivado -mode batch -source rm_impl.tcl -tclargs
##          <static_dir> <rm_name> <rm_synth.dcp> <out_dir>
###############################################################################

source [file join [file dirname [info script]] dfx_common.tcl]

set static_dir [lindex $argv 0]
set rm_name [lindex $argv 1]
set rm_dcp [lindex $argv 2]
set out_dir [lindex $argv 3]

file mkdir $out_dir

open_checkpoint $static_dir/static_locked.dcp
read_checkpoint -cell $dfx_rp_cell $rm_dcp

dfx_implement $out_dir/reports
write_checkpoint -force $out_dir/config_routed.dcp

# a partial bitstream is only safe on the static it was verified against
set report $out_dir/reports/pr-verify.rpt
pr_verify -initial $static_dir/config_routed.dcp -additional $out_dir/config_routed.dcp -file $report
set report_file [open $report r]
set verified [string match "*are compatible*" [read $report_file]]
close $report_file
if {!$verified} {
  error "dfx: pr_verify failed for $rm_name"
}

write_bitstream -force -cell $dfx_rp_cell $out_dir/${rm_name}_partial.bit
