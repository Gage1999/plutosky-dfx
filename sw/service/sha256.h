/*
 * SHA-256 of a file, for checking module files against the DFX manifest
 */
#ifndef SHA256_H
#define SHA256_H

#define SHA256_HEX_BYTES 65

/* Write the lower-case hex digest of the file at path into hex; returns 0 or a negative errno */
int sha256_file_hex(const char *path, char hex[SHA256_HEX_BYTES]);

#endif
