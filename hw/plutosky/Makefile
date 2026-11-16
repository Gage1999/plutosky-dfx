####################################################################################
## PlutoSky project build rules
####################################################################################

PROJECT_NAME := plutosky

# Out of tree: ADI_HDL_DIR must name the pinned ADI HDL checkout
ADI_HDL_DIR ?= $(abspath ../../third_party/adi-hdl)
export ADI_HDL_DIR

M_DEPS += system_ps_bd.tcl
M_DEPS += system_datapath_bd.tcl
M_DEPS += system_shell_bd.tcl
M_DEPS += $(wildcard ../ip/common/*.v ../ip/shell/*.v ../ip/spectrum_v1/*.v ../ip/rm_common/*.v)
M_DEPS += $(ADI_HDL_DIR)/library/common/ad_iobuf.v

LIB_DEPS += axi_ad9361
LIB_DEPS += axi_dmac
LIB_DEPS += axi_sysid
LIB_DEPS += sysid_rom
LIB_DEPS += util_pack/util_cpack2
LIB_DEPS += util_pack/util_upack2
LIB_DEPS += util_rfifo
LIB_DEPS += util_tdd_sync
LIB_DEPS += util_wfifo
LIB_DEPS += xilinx/util_clkdiv

include $(ADI_HDL_DIR)/projects/scripts/project-xilinx.mk
