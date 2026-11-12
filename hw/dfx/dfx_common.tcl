###############################################################################
## Shared settings and steps of the DFX flow: the partition cell, the
## implementation recipe and the checks every configuration must pass
###############################################################################

set dfx_part xc7z020clg400-2
set dfx_rp_cell i_system_wrapper/system_i/rm

## Places and routes the open design, writes its reports under report_dir
## and fails unless routing is complete and timing is met
proc dfx_implement {report_dir} {

  file mkdir $report_dir

  opt_design -directive Explore
  place_design -directive Explore
  phys_opt_design -directive Explore
  route_design -directive Explore

  report_timing_summary -file $report_dir/timing-summary.rpt
  report_utilization -file $report_dir/utilization.rpt
  report_utilization -pblocks [get_pblocks pblock_rm] -file $report_dir/utilization-pblock.rpt
  report_route_status -file $report_dir/route-status.rpt
  report_drc -file $report_dir/drc.rpt

  set unrouted [llength [get_nets -quiet -hierarchical -filter {ROUTE_STATUS == UNROUTED || ROUTE_STATUS == CONFLICTS}]]
  if {$unrouted != 0} {
    error "dfx: $unrouted nets are not routed"
  }
  set setup_slack [get_property SLACK [get_timing_paths -max_paths 1 -setup]]
  set hold_slack [get_property SLACK [get_timing_paths -max_paths 1 -hold]]
  puts "dfx: setup slack $setup_slack ns, hold slack $hold_slack ns"
  if {$setup_slack < 0 || $hold_slack < 0} {
    error "dfx: timing not met"
  }
}
