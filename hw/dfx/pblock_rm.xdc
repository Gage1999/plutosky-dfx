# Floorplan of the reconfigurable partition: both top clock regions, fabric sites only
create_pblock pblock_rm
add_cells_to_pblock [get_pblocks pblock_rm] [get_cells i_system_wrapper/system_i/rm]
# slice columns X68 to X79 are left out: Vivado snaps the range around them
resize_pblock [get_pblocks pblock_rm] -add {SLICE_X26Y100:SLICE_X67Y149 SLICE_X80Y100:SLICE_X113Y149}
resize_pblock [get_pblocks pblock_rm] -add {RAMB18_X2Y40:RAMB18_X5Y59 RAMB36_X2Y20:RAMB36_X5Y29}
resize_pblock [get_pblocks pblock_rm] -add {DSP48_X2Y40:DSP48_X4Y59}
# needs a Pblock of full clock region height: gives the RM its initial values after a load
set_property RESET_AFTER_RECONFIG true [get_pblocks pblock_rm]
set_property SNAPPING_MODE ON [get_pblocks pblock_rm]
