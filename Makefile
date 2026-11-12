# PlutoSky DFX top-level build: bitstream, BOOT.bin, kernel, device tree, SD bundle
# Machine-specific settings come from .env (see .env.example); outputs go to build/

SHELL := /bin/bash
.SHELLFLAGS := -eo pipefail -c

-include .env

REPO_ROOT := $(abspath .)
BUILD := $(REPO_ROOT)/build
DOWNLOADS := $(BUILD)/downloads
ADI_HDL_DIR := $(REPO_ROOT)/third_party/adi-hdl
LINUX_SRC := $(REPO_ROOT)/third_party/adi-linux
export ADI_HDL_DIR PLUTO_HOST BACKUP_DIR

# empty VIVADO_SETTINGS means Vivado 2023.2 is already on PATH
VIVADO_ENV := $(if $(VIVADO_SETTINGS),source $(VIVADO_SETTINGS) >/dev/null &&,)
MKIMAGE ?= mkimage
JOBS ?= $(shell nproc)

TOOLCHAIN_NAME := arm-gnu-toolchain-13.3.rel1-x86_64-arm-none-linux-gnueabihf
CROSS_COMPILE := $(BUILD)/toolchain/$(TOOLCHAIN_NAME)/bin/arm-none-linux-gnueabihf-

HDL_PROJECT := $(REPO_ROOT)/hw/plutosky
BITSTREAM := $(BUILD)/hw/system_top.bit
XSA := $(BUILD)/hw/system_top.xsa
HW_SOURCES := $(wildcard $(HDL_PROJECT)/*.tcl $(HDL_PROJECT)/*.v $(HDL_PROJECT)/*.xdc) \
	$(wildcard hw/ip/*/*.v) $(HDL_PROJECT)/Makefile

# a submodule's HEAD file is rewritten on checkout, so it keys rebuilds to the pinned commit
submodule_head = $(shell git -C $(1) rev-parse --absolute-git-dir 2>/dev/null)/HEAD
ADI_HDL_HEAD := $(call submodule_head,$(ADI_HDL_DIR))
LINUX_HEAD := $(call submodule_head,$(LINUX_SRC))

KERNEL_OUT := $(BUILD)/linux
KERNEL_IMAGE ?= uImage-plutosky
KERNEL_TITLE ?= Linux 6.1 PlutoSky DFX
DTB_IMAGE ?= devicetree-plutosky.dtb
SD_DIR := $(BUILD)/sd
UENV := $(BUILD)/uenv/uEnv.txt

# pin every kernel build stamp to the source commit so rebuilds are reproducible
SOURCE_DATE_EPOCH := $(shell git -C $(LINUX_SRC) log -1 --format=%ct 2>/dev/null)
KERNEL_STAMP := KBUILD_BUILD_TIMESTAMP="$(shell date -u -d @$(SOURCE_DATE_EPOCH) 2>/dev/null)" \
	KBUILD_BUILD_USER=plutosky KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1
# vmlinux debug info feeds the build-ID note copied into zImage, so the checkout
# path must be mapped out of it too or the image differs per checkout
KERNEL_PREFIX_MAP := -ffile-prefix-map=$(REPO_ROOT)/=
KERNEL_MAKE := $(MAKE) -C $(LINUX_SRC) O=$(KERNEL_OUT) ARCH=arm CROSS_COMPILE=$(CROSS_COMPILE) \
	KCFLAGS="$(KERNEL_PREFIX_MAP)" KAFLAGS="$(KERNEL_PREFIX_MAP)"

.PHONY: all fetch toolchain bitstream boot kernel dtb uenv bundle check \
	check-dts check-defconfig sim reports backup flash smoke shell-test clean distclean help FORCE

all: bundle

help:
	@echo "fetch            download and verify pinned vendor files and toolchain"
	@echo "toolchain        extract the pinned cross toolchain into build/toolchain"
	@echo "bitstream        build the Vivado project, copy .bit and .xsa to build/hw"
	@echo "boot             package BOOT.bin (vendor FSBL + bitstream + vendor U-Boot)"
	@echo "kernel           build the Linux uImage from sw/linux/plutosky_dfx_defconfig"
	@echo "dtb              compile sw/devicetree/plutosky.dts"
	@echo "uenv             generate uEnv.txt selecting KERNEL_IMAGE and DTB_IMAGE"
	@echo "bundle           assemble the SD card file set and manifest in build/sd"
	@echo "check            check-dts and check-defconfig"
	@echo "check-dts        vendor device tree round trip, then diff against plutosky.dts"
	@echo "check-defconfig  committed defconfig is stable under olddefconfig"
	@echo "sim              lint and simulate the custom RTL in hw/ip (verilator, iverilog, xsim)"
	@echo "reports          Vivado utilization and timing reports into build/hw/reports"
	@echo "backup           snapshot the board's SD FAT partition (read only)"
	@echo "flash            back up, then replace the SD card contents with build/sd"
	@echo "smoke            run the on-board checks over SSH, pass or fail per step"
	@echo "shell-test       run the static shell and egress DMA checks over SSH"
	@echo "clean            remove build outputs, keep downloads, toolchain and kernel tree"
	@echo "distclean        remove build/ and the Vivado project output"

fetch: $(BUILD)/.fetched

$(BUILD)/.fetched: third_party/downloads.lock tools/fetch.sh
	tools/fetch.sh $(DOWNLOADS)
	@touch $@

toolchain: $(BUILD)/toolchain/.extracted

TOOLCHAIN_TARBALL := $(DOWNLOADS)/toolchain/$(TOOLCHAIN_NAME).tar.xz

$(TOOLCHAIN_TARBALL): | $(BUILD)/.fetched

# keyed to the tarball, which fetch.sh never rewrites once verified, so a
# re-fetch does not wipe a toolchain that a running build is using
$(BUILD)/toolchain/.extracted: $(TOOLCHAIN_TARBALL)
	rm -rf $(BUILD)/toolchain && mkdir -p $(BUILD)/toolchain
	tar -xJf $< -C $(BUILD)/toolchain
	@touch $@

# ADI's project make owns dependency tracking for the IP library and project
bitstream:
	$(VIVADO_ENV) $(MAKE) -C $(HDL_PROJECT)
	mkdir -p $(BUILD)/hw
	cp $(HDL_PROJECT)/plutosky.runs/impl_1/system_top.bit $(BITSTREAM)
	cp $(HDL_PROJECT)/plutosky.sdk/system_top.xsa $(XSA)

# an edit under hw/ or a new ADI HDL pin re-runs ADI's make, which decides what to rebuild
$(BITSTREAM): $(HW_SOURCES) $(ADI_HDL_HEAD)
	$(MAKE) bitstream

boot: $(BUILD)/boot/BOOT.bin

$(BUILD)/boot/BOOT.bin: $(BITSTREAM) $(BUILD)/toolchain/.extracted tools/make-boot.sh
	$(VIVADO_ENV) tools/make-boot.sh $(DOWNLOADS)/vendor/BOOT.bin $(BITSTREAM) \
		$(CROSS_COMPILE) $(BUILD)/boot

kernel: $(BUILD)/kernel/$(KERNEL_IMAGE)

$(BUILD)/kernel/$(KERNEL_IMAGE): sw/linux/plutosky_dfx_defconfig $(BUILD)/toolchain/.extracted \
		$(LINUX_HEAD)
	mkdir -p $(KERNEL_OUT) $(BUILD)/kernel
	cp sw/linux/plutosky_dfx_defconfig $(KERNEL_OUT)/.config
	$(KERNEL_MAKE) olddefconfig
	$(KERNEL_STAMP) $(KERNEL_MAKE) -j$(JOBS) zImage
	SOURCE_DATE_EPOCH=$(SOURCE_DATE_EPOCH) $(MKIMAGE) -A arm -O linux -T kernel -C none \
		-a 0x8000 -e 0x8000 -n "$(KERNEL_TITLE)" \
		-d $(KERNEL_OUT)/arch/arm/boot/zImage $@

dtb: $(BUILD)/dt/$(DTB_IMAGE)

# no -@: labels are gone after decompiling, so -@ would emit an empty __symbols__
# and break overlays; the tree carries the vendor __symbols__ node as literal data
$(BUILD)/dt/$(DTB_IMAGE): sw/devicetree/plutosky.dts
	mkdir -p $(BUILD)/dt
	dtc -q -I dts -O dtb -o $@ $<

uenv: $(UENV)

# regenerated every run because KERNEL_IMAGE and DTB_IMAGE can change on the command
# line; replaced only when the content differs, so its timestamp tracks real changes
$(UENV): $(BUILD)/.fetched FORCE
	mkdir -p $(@D)
	sed -e 's/^kernel_image=.*/kernel_image=$(KERNEL_IMAGE)/' \
		-e 's/^devicetree_image=.*/devicetree_image=$(DTB_IMAGE)/' \
		$(DOWNLOADS)/vendor/uEnv.txt > $@.new
	if cmp -s $@.new $@; then rm $@.new; else mv $@.new $@; fi

# emptied first: the manifest hashes every file present, so leftovers would be listed
bundle: boot kernel dtb uenv
	rm -rf $(SD_DIR) && mkdir -p $(SD_DIR)
	cp $(BUILD)/boot/BOOT.bin $(BUILD)/kernel/$(KERNEL_IMAGE) $(BUILD)/dt/$(DTB_IMAGE) \
		$(DOWNLOADS)/vendor/uramdisk.image.gz $(UENV) $(SD_DIR)/
	tools/write-manifest.py $(SD_DIR) $(BITSTREAM)

check: check-dts check-defconfig

# the pristine decompilation must recompile to the vendor DTB byte for byte,
# so any difference in plutosky.dts is attributable to its own edits
check-dts: $(BUILD)/.fetched
	mkdir -p $(BUILD)/dt
	dtc -q -I dts -O dtb -o $(BUILD)/dt/vendor-roundtrip.dtb sw/devicetree/vendor-decompiled.dts
	cmp $(BUILD)/dt/vendor-roundtrip.dtb $(DOWNLOADS)/vendor/devicetree.dtb
	@echo "check-dts: vendor round trip is byte identical"
	@diff sw/devicetree/vendor-decompiled.dts sw/devicetree/plutosky.dts || true

check-defconfig: $(BUILD)/toolchain/.extracted
	mkdir -p $(KERNEL_OUT)
	cp sw/linux/plutosky_dfx_defconfig $(KERNEL_OUT)/.config
	$(KERNEL_MAKE) olddefconfig savedefconfig >/dev/null
	cmp $(KERNEL_OUT)/defconfig sw/linux/plutosky_dfx_defconfig
	@echo "check-defconfig: committed defconfig is stable under olddefconfig"

# ingress_cdc runs in Vivado's simulator: the XPM FIFO model needs it
sim:
	$(VIVADO_ENV) $(MAKE) -C hw/ip sim SIM_BUILD=$(BUILD)/sim

reports:
	mkdir -p $(BUILD)/hw/reports
	cd $(BUILD)/hw/reports && $(VIVADO_ENV) vivado -mode batch -nojournal -nolog \
		-source $(REPO_ROOT)/tools/vivado-reports.tcl -tclargs $(HDL_PROJECT)/plutosky.xpr

backup:
	tools/backup-pluto-sd.py

# deliberately not dependent on bundle: it flashes what make bundle last built
flash:
	tools/flash-pluto-sd.py $(FLASH_ARGS)

smoke:
	tools/smoke-test.py $(SMOKE_ARGS)

shell-test:
	tools/shell-test.py $(SHELL_TEST_ARGS)

clean:
	rm -rf $(BUILD)/hw $(BUILD)/boot $(BUILD)/kernel $(BUILD)/dt $(BUILD)/uenv $(SD_DIR)

distclean: clean
	rm -rf $(BUILD)
	-$(VIVADO_ENV) $(MAKE) -C $(HDL_PROJECT) clean

FORCE:
