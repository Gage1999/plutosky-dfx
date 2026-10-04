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

TOOLCHAIN_NAME := gcc-linaro-7.3.1-2018.05-x86_64_arm-linux-gnueabihf
CROSS_COMPILE := $(BUILD)/toolchain/$(TOOLCHAIN_NAME)/bin/arm-linux-gnueabihf-

HDL_PROJECT := $(REPO_ROOT)/hw/plutosky
BITSTREAM := $(BUILD)/hw/system_top.bit
XSA := $(BUILD)/hw/system_top.xsa

KERNEL_OUT := $(BUILD)/linux
KERNEL_IMAGE ?= uImage-plutosky
KERNEL_TITLE ?= Linux 6.1 PlutoSky DFX
DTB_IMAGE ?= devicetree-plutosky.dtb
SD_DIR := $(BUILD)/sd

# pin every kernel build stamp to the source commit so rebuilds are reproducible
SOURCE_DATE_EPOCH := $(shell git -C $(LINUX_SRC) log -1 --format=%ct 2>/dev/null)
KERNEL_STAMP := KBUILD_BUILD_TIMESTAMP="$(shell date -u -d @$(SOURCE_DATE_EPOCH) 2>/dev/null)" \
	KBUILD_BUILD_USER=plutosky KBUILD_BUILD_HOST=build KBUILD_BUILD_VERSION=1
KERNEL_MAKE := $(MAKE) -C $(LINUX_SRC) O=$(KERNEL_OUT) ARCH=arm CROSS_COMPILE=$(CROSS_COMPILE)

.PHONY: all fetch toolchain bitstream boot kernel dtb uenv bundle check \
	check-dts check-defconfig reports backup smoke clean distclean help

all: bundle

help:
	@echo "fetch      download and verify pinned vendor files and toolchain"
	@echo "bitstream  build the Vivado project, copy .bit and .xsa to build/hw"
	@echo "boot       package BOOT.bin (vendor FSBL + bitstream + vendor U-Boot)"
	@echo "kernel     build the Linux uImage from sw/linux/plutosky_dfx_defconfig"
	@echo "dtb        compile sw/devicetree/plutosky.dts"
	@echo "bundle     assemble the SD card file set and manifest in build/sd"
	@echo "check      device tree round trip and defconfig drift checks"
	@echo "reports    Vivado utilization and timing reports into build/hw/reports"
	@echo "backup     snapshot the board's SD FAT partition (read only)"
	@echo "smoke      run the on-board checks over SSH, pass or fail per step"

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

$(BITSTREAM):
	$(MAKE) bitstream

boot: $(BUILD)/boot/BOOT.bin

$(BUILD)/boot/BOOT.bin: $(BITSTREAM) $(BUILD)/toolchain/.extracted tools/make-boot.sh
	$(VIVADO_ENV) tools/make-boot.sh $(DOWNLOADS)/vendor/BOOT.bin $(BITSTREAM) \
		$(CROSS_COMPILE) $(BUILD)/boot

kernel: $(BUILD)/kernel/$(KERNEL_IMAGE)

$(BUILD)/kernel/$(KERNEL_IMAGE): sw/linux/plutosky_dfx_defconfig $(BUILD)/toolchain/.extracted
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

uenv: $(BUILD)/sd/uEnv.txt

$(BUILD)/sd/uEnv.txt: $(BUILD)/.fetched
	mkdir -p $(SD_DIR)
	sed -e 's/^kernel_image=.*/kernel_image=$(KERNEL_IMAGE)/' \
		-e 's/^devicetree_image=.*/devicetree_image=$(DTB_IMAGE)/' \
		$(DOWNLOADS)/vendor/uEnv.txt > $@

bundle: boot kernel dtb uenv
	cp $(BUILD)/boot/BOOT.bin $(BUILD)/kernel/$(KERNEL_IMAGE) $(BUILD)/dt/$(DTB_IMAGE) \
		$(DOWNLOADS)/vendor/uramdisk.image.gz $(SD_DIR)/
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

reports:
	mkdir -p $(BUILD)/hw/reports
	cd $(BUILD)/hw/reports && $(VIVADO_ENV) vivado -mode batch -nojournal -nolog \
		-source $(REPO_ROOT)/tools/vivado-reports.tcl -tclargs $(HDL_PROJECT)/plutosky.xpr

backup:
	tools/backup-pluto-sd.py

smoke:
	tools/smoke-test.py $(SMOKE_ARGS)

clean:
	rm -rf $(BUILD)/hw $(BUILD)/boot $(BUILD)/kernel $(BUILD)/dt $(SD_DIR)

distclean: clean
	rm -rf $(BUILD)
	-$(VIVADO_ENV) $(MAKE) -C $(HDL_PROJECT) clean
