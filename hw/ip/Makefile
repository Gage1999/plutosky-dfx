# Lint and simulation for the custom RTL; outputs go to build/sim

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c

SIM_BUILD ?= $(abspath ../../build/sim)

AXIL := common/axil_slave_if.v
RM_COMMON := rm_common/rm_ctrl.v $(AXIL)
NULL_V1 := null_v1/null_v1.v $(RM_COMMON)
SPECTRUM_V1 := spectrum_v1/spectrum_v1.v spectrum_v1/spectrum_v1_rom.v common/sdp_ram.v $(RM_COMMON)
SPECTRUM_MODEL := spectrum_v1/tb/spectrum_model.py
FM_V1 := fm_v1/fm_v1.v fm_v1/fm_v1_rom.v common/sdp_ram.v $(RM_COMMON)
FM_MODEL := fm_v1/tb/fm_model.py
SHELL_RTL := shell/shell_top.v shell/shell_ctrl.v shell/rm_decoupler.v shell/ingress_gate.v shell/egress_gate.v
LINT := verilator --lint-only -Wall -Wno-DECLFILENAME

CAPTURE_COUNTERS := capture/capture_counters.v $(AXIL)
ADI_LIB := $(abspath ../../third_party/adi-hdl/library)
ADI_DMAC := $(addprefix $(ADI_LIB)/axi_dmac/,axi_dmac_transfer.v dmac_2d_transfer.v dmac_sg.v \
	request_arb.v request_generator.v splitter.v axi_dmac_resize_src.v axi_dmac_resize_dest.v \
	axi_dmac_burst_memory.v axi_dmac_reset_manager.v data_mover.v axi_register_slice.v \
	src_fifo_inf.v axi_dmac_response_manager.v dest_axi_mm.v response_handler.v \
	address_generator.v tb/axi_write_slave.v tb/axi_slave.v) \
	$(ADI_LIB)/util_axis_fifo/util_axis_fifo.v $(ADI_LIB)/util_cdc/sync_bits.v \
	$(ADI_LIB)/util_cdc/sync_event.v $(ADI_LIB)/common/ad_mem_asym.v

XPM := $(XILINX_VIVADO)/data/ip/xpm
XPM_SOURCES := $(XPM)/xpm_cdc/hdl/xpm_cdc.sv $(XPM)/xpm_memory/hdl/xpm_memory.sv \
	$(XPM)/xpm_fifo/hdl/xpm_fifo.sv $(XILINX_VIVADO)/data/verilog/src/glbl.v

.PHONY: sim lint sim-null_v1 sim-spectrum_v1 sim-fm_v1 sim-shell sim-spectrum_static sim-ingress_cdc \
	sim-capture_counters

sim: lint sim-null_v1 sim-spectrum_v1 sim-fm_v1 sim-shell sim-spectrum_static sim-ingress_cdc sim-capture_counters

lint:
	$(LINT) --top-module null_v1 $(NULL_V1)
	$(LINT) --top-module spectrum_v1 $(SPECTRUM_V1)
	$(LINT) --top-module fm_v1 $(FM_V1)
	$(LINT) --top-module shell_ctrl shell/shell_ctrl.v $(AXIL)
	$(LINT) --top-module rm_decoupler shell/rm_decoupler.v $(AXIL)
	$(LINT) --top-module ingress_gate shell/ingress_gate.v
	$(LINT) --top-module egress_gate shell/egress_gate.v
	$(LINT) --top-module shell_top $(SHELL_RTL) $(AXIL)
	$(LINT) --top-module spectrum_static shell/spectrum_static.v $(SPECTRUM_V1)
	$(LINT) --top-module capture_counters_core capture/capture_counters.v

# a run that ends without printing PASS is a failure
sim-null_v1:
	mkdir -p $(SIM_BUILD)
	iverilog -g2012 -Wall -o $(SIM_BUILD)/null_v1_tb.vvp null_v1/tb/null_v1_tb.sv $(NULL_V1)
	vvp -n $(SIM_BUILD)/null_v1_tb.vvp | tee $(SIM_BUILD)/null_v1_tb.log
	grep -qx PASS $(SIM_BUILD)/null_v1_tb.log

# the model checks itself against floating point, the committed ROM against the model,
# supplies the vectors the test bench compares bit for bit, and checks the full-rate rows it logged
sim-spectrum_v1:
	mkdir -p $(SIM_BUILD)/spectrum_v1
	$(SPECTRUM_MODEL) --check --write-rom $(SIM_BUILD)/spectrum_v1/rom.v --vectors $(SIM_BUILD)/spectrum_v1
	cmp $(SIM_BUILD)/spectrum_v1/rom.v spectrum_v1/spectrum_v1_rom.v
	iverilog -g2012 -Wall -I $(SIM_BUILD)/spectrum_v1 -o $(SIM_BUILD)/spectrum_v1_tb.vvp \
		spectrum_v1/tb/spectrum_v1_tb.sv common/tb/axil_master_bfm.sv $(SPECTRUM_V1)
	cd $(SIM_BUILD)/spectrum_v1 && vvp -n ../spectrum_v1_tb.vvp | tee ../spectrum_v1_tb.log
	grep -qx PASS $(SIM_BUILD)/spectrum_v1_tb.log
	$(SPECTRUM_MODEL) --check-run $(SIM_BUILD)/spectrum_v1

# the model checks itself against floating point, the committed ROM against the model, and supplies the
# vectors and case script the test bench compares word for word
sim-fm_v1:
	mkdir -p $(SIM_BUILD)/fm_v1
	$(FM_MODEL) --check --write-rom $(SIM_BUILD)/fm_v1/rom.v --vectors $(SIM_BUILD)/fm_v1
	cmp $(SIM_BUILD)/fm_v1/rom.v fm_v1/fm_v1_rom.v
	iverilog -g2012 -Wall -I $(SIM_BUILD)/fm_v1 -o $(SIM_BUILD)/fm_v1_tb.vvp \
		fm_v1/tb/fm_v1_tb.sv common/tb/axil_master_bfm.sv $(FM_V1)
	cd $(SIM_BUILD)/fm_v1 && vvp -n ../fm_v1_tb.vvp | tee ../fm_v1_tb.log
	grep -qx PASS $(SIM_BUILD)/fm_v1_tb.log

sim-shell:
	mkdir -p $(SIM_BUILD)
	iverilog -g2012 -Wall -o $(SIM_BUILD)/shell_tb.vvp shell/tb/shell_tb.sv \
		common/tb/axil_master_bfm.sv $(SHELL_RTL) $(NULL_V1)
	vvp -n $(SIM_BUILD)/shell_tb.vvp | tee $(SIM_BUILD)/shell_tb.log
	grep -qx PASS $(SIM_BUILD)/shell_tb.log

# the spectrum as a fixed cell behind a shell of its own, on the vectors sim-spectrum_v1 wrote
sim-spectrum_static: sim-spectrum_v1
	iverilog -g2012 -Wall -I $(SIM_BUILD)/spectrum_v1 -o $(SIM_BUILD)/spectrum_static_tb.vvp \
		shell/tb/spectrum_static_tb.sv common/tb/axil_master_bfm.sv shell/spectrum_static.v \
		$(SHELL_RTL) $(SPECTRUM_V1)
	cd $(SIM_BUILD)/spectrum_v1 && vvp -n ../spectrum_static_tb.vvp | tee ../spectrum_static_tb.log
	grep -qx PASS $(SIM_BUILD)/spectrum_static_tb.log

# xsim, not iverilog: ingress_cdc instantiates the XPM FIFO, so Vivado must be on PATH
# ingress_cdc is not linted: verilator cannot read the XPM sources
sim-ingress_cdc:
	test -n "$(XILINX_VIVADO)" || { echo "sim-ingress_cdc: Vivado is not on PATH"; exit 1; }
	mkdir -p $(SIM_BUILD)/ingress_cdc
	cd $(SIM_BUILD)/ingress_cdc && xvlog -nolog -sv $(XPM_SOURCES) \
		$(CURDIR)/shell/ingress_cdc.v $(CURDIR)/shell/tb/ingress_cdc_tb.sv
	cd $(SIM_BUILD)/ingress_cdc && xelab -nolog -timescale 1ns/100ps ingress_cdc_tb glbl -s ingress_cdc_tb
	cd $(SIM_BUILD)/ingress_cdc && xsim -nolog ingress_cdc_tb -R | tee $(SIM_BUILD)/ingress_cdc_tb.log
	grep -qx PASS $(SIM_BUILD)/ingress_cdc_tb.log

# xsim against ADI's own DMA core: its util_axis_fifo has a zero-width repeat in a branch the
# DMA never takes, which xelab rejects unless relaxed.  The register block is not linted:
# verilator cannot read the XPM sources
sim-capture_counters:
	test -n "$(XILINX_VIVADO)" || { echo "sim-capture_counters: Vivado is not on PATH"; exit 1; }
	mkdir -p $(SIM_BUILD)/capture_counters
	cd $(SIM_BUILD)/capture_counters && xvlog -nolog -sv -i $(ADI_LIB)/axi_dmac $(XPM_SOURCES) $(ADI_DMAC) \
		$(addprefix $(CURDIR)/,$(CAPTURE_COUNTERS)) $(CURDIR)/capture/tb/capture_counters_tb.sv
	cd $(SIM_BUILD)/capture_counters && xelab -nolog --relax -timescale 1ns/100ps capture_counters_tb glbl \
		-s capture_counters_tb
	cd $(SIM_BUILD)/capture_counters && xsim -nolog capture_counters_tb -R | tee $(SIM_BUILD)/capture_counters_tb.log
	grep -qx PASS $(SIM_BUILD)/capture_counters_tb.log
