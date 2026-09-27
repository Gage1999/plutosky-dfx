# Open a Vivado project in batch mode and write utilization, timing and IP status reports
# Usage: vivado -mode batch -source vivado-reports.tcl -tclargs <project.xpr>

open_project [lindex $argv 0]

puts "Part: [get_property PART [current_project]]"
puts "Top:  [get_property top [current_fileset]]"

report_ip_status -file ip-status.rpt
report_utilization -file utilization.rpt
report_timing_summary -file timing-summary.rpt

puts "Block designs:"
puts [get_files -quiet -filter {FILE_TYPE == "Block Designs"}]

puts "Constraint files:"
puts [get_files -quiet -filter {FILE_TYPE == "XDC"}]

close_project
