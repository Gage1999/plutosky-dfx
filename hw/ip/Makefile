# Lint and simulation for the custom RTL; outputs go to build/sim

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c

SIM_BUILD ?= $(abspath ../../build/sim)

AXIL := common/axil_slave_if.v
RM_COMMON := rm_common/rm_ctrl.v $(AXIL)
NULL_V1 := null_v1/null_v1.v $(RM_COMMON)
SPECTRUM_V1 := spectrum_v1/spectrum_v1.v spectrum_v1/spectrum_v1_rom.v common/sdp_ram.v $(RM_COMMON)
SPECTRUM_MODEL := spectrum_v1/tb/spectrum_model.py
SHELL_RTL := shell/shell_top.v shell/shell_ctrl.v shell/rm_decoupler.v shell/ingress_gate.v shell/egress_gate.v
LINT := verilator --lint-only -Wall -Wno-DECLFILENAME

XPM := $(XILINX_VIVADO)/data/ip/xpm
XPM_SOURCES := $(XPM)/xpm_cdc/hdl/xpm_cdc.sv $(XPM)/xpm_memory/hdl/xpm_memory.sv \
	$(XPM)/xpm_fifo/hdl/xpm_fifo.sv $(XILINX_VIVADO)/data/verilog/src/glbl.v

.PHONY: sim lint sim-null_v1 sim-spectrum_v1 sim-shell sim-spectrum_static sim-ingress_cdc

sim: lint sim-null_v1 sim-spectrum_v1 sim-shell sim-spectrum_static sim-ingress_cdc

lint:
	$(LINT) --top-module null_v1 $(NULL_V1)
	$(LINT) --top-module spectrum_v1 $(SPECTRUM_V1)
	$(LINT) --top-module shell_ctrl shell/shell_ctrl.v $(AXIL)
	$(LINT) --top-module rm_decoupler shell/rm_decoupler.v $(AXIL)
	$(LINT) --top-module ingress_gate shell/ingress_gate.v
	$(LINT) --top-module egress_gate shell/egress_gate.v
	$(LINT) --top-module shell_top $(SHELL_RTL) $(AXIL)
	$(LINT) --top-module spectrum_static shell/spectrum_static.v $(SPECTRUM_V1)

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
