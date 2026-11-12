###############################################################################
## PlutoSky project definition
## The part is not inferred: adi_project's board table has no plutosky entry
###############################################################################

# ADI_HDL_DIR must name the pinned ADI HDL checkout: the project lives outside it
source $::env(ADI_HDL_DIR)/scripts/adi_env.tcl
source $ad_hdl_dir/projects/scripts/adi_project_xilinx.tcl
source $ad_hdl_dir/projects/scripts/adi_board.tcl

adi_project_create plutosky 0 {} "xc7z020clg400-2"

adi_project_files plutosky [list \
  "system_top.v" \
  "system_constr.xdc" \
  "$ad_hdl_dir/library/common/ad_iobuf.v" ]

# synthesis only: the DFX flow in hw/dfx implements the design, because the
# RM cell is a placeholder here
if {$ADI_USE_OOC_SYNTHESIS == 1} {
  launch_runs -jobs $ADI_MAX_OOC_JOBS system_*_synth_1 synth_1
} else {
  launch_runs synth_1
}
wait_on_run synth_1
if {[get_property PROGRESS [get_runs synth_1]] ne "100%"} {
  error "synth_1 did not complete"
}

file mkdir plutosky.sdk
write_hw_platform -fixed -force -file plutosky.sdk/system_top.xsa
