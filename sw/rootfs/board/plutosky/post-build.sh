#!/bin/sh
# Buildroot post-build step: install the device service and UI, set the root login
# Inputs from the environment: PLUTOSKY_SERVICE, PLUTOSKY_UI_DIR, PLUTOSKY_VERSION,
# and optionally PLUTOSKY_ROOT_PASSWORD
set -e

INSTALL_DIR="${TARGET_DIR}/opt/plutosky"

rm -rf "${INSTALL_DIR}"
install -D -m 0755 "${PLUTOSKY_SERVICE}" "${INSTALL_DIR}/bin/plutosky-service"
mkdir -p "${INSTALL_DIR}/ui"
cp -r "${PLUTOSKY_UI_DIR}/." "${INSTALL_DIR}/ui/"
echo "${PLUTOSKY_VERSION}" > "${INSTALL_DIR}/VERSION"

chmod 0755 "${TARGET_DIR}"/etc/init.d/S*

# the kernel reads partial bitstreams from here; the service copies each one in before a load
mkdir -p "${TARGET_DIR}/lib/firmware"

# the dropbear package links /etc/dropbear into /var/run; a real directory lets S45sshkeys fill it
rm -rf "${TARGET_DIR}/etc/dropbear"
mkdir -p "${TARGET_DIR}/etc/dropbear"

grep -q debugfs "${TARGET_DIR}/etc/inittab" || sed -i '/now run any rc scripts/i\
::sysinit:/bin/mount -t debugfs none /sys/kernel/debug' "${TARGET_DIR}/etc/inittab"

# with no password given the account is locked: an empty field would be a login with no password
if [ -n "${PLUTOSKY_ROOT_PASSWORD}" ]; then
	hash=$(openssl passwd -5 "${PLUTOSKY_ROOT_PASSWORD}")
else
	hash='*'
fi
sed -i "s,^root:[^:]*:,root:${hash}:," "${TARGET_DIR}/etc/shadow"
