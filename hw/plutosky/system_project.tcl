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

adi_project_run plutosky
source $ad_hdl_dir/library/axi_ad9361/axi_ad9361_delay.tcl

set_property strategy Performance_Explore [get_runs impl_1]
