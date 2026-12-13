#!/usr/bin/env python3
"""Generate an ML-DSA-65 (Dilithium3) keypair for MolTrust.

Usage:
    python scripts/generate_dilithium_keys.py --out-dir DIR [--kms-key-id KEY]

    e.g. --kms-key-id "$KMS_KEY_ID" (the KMS key the API decrypts with)

The secret key is written as RAW BYTES (4032 bytes) to
DIR/dilithium_secret_key.bin, under umask 077 and with mode 0600. It is never
printed, not as hex and not as base64. app/crypto/dilithium.py accepts the
KMS plaintext only in this form (ops PQC-KMS-RAW): the hex form is 8064
bytes, and AWS KMS Encrypt takes at most 4096 bytes of plaintext
(https://docs.aws.amazon.com/kms/latest/APIReference/API_Encrypt.html).

The public key is printed to stdout (it is not secret) and written to
DIR/dilithium_public_key.hex.

With --kms-key-id the script encrypts the binary file itself:

    aws kms encrypt --key-id KEY --plaintext fileb://DIR/dilithium_secret_key.bin \
        --output text --query CiphertextBlob

after checking that the file is exactly 4032 bytes. The ciphertext goes to
DIR/dilithium_private_key.encrypted (the value of
DILITHIUM_PRIVATE_KEY_ENCRYPTED). The plaintext file is overwritten and
removed before the script exits, on success and on every failure, including
a failed size check and an interrupted aws call.

Without --kms-key-id the binary file stays in DIR; docs/pqc-liboqs-install.md
shows the manual encryption with the same size check and cleanup.

Exit codes: 0 success, 1 setup error (liboqs, out dir), 2 size check failed,
3 KMS encryption failed.
"""
import argparse
import os
import stat
import subprocess
import sys

SECRET_KEY_BYTES = 4032
PUBLIC_KEY_BYTES = 1952
KMS_ENCRYPT_MAX_BYTES = 4096

SECRET_FILE = "dilithium_secret_key.bin"
PUBLIC_FILE = "dilithium_public_key.hex"
ENCRYPTED_FILE = "dilithium_private_key.encrypted"

EXIT_SETUP = 1
EXIT_SIZE = 2
EXIT_KMS = 3


class SizeCheckError(RuntimeError):
    pass


class KmsEncryptError(RuntimeError):
    pass


def _err(msg: str) -> None:
    print(f"Error: {msg}", file=sys.stderr)


def write_secret_file(path: str, data: bytes) -> None:
    """Write raw bytes to a new 0600 file. Refuses to overwrite."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR)
        view = memoryview(data)
        while view:
            n = os.write(fd, view)
            view = view[n:]
        os.fsync(fd)
    finally:
        os.close(fd)


def shred(path: str) -> None:
    """Overwrite a file with random bytes, then zeros, fsync, and unlink.

    Portable stand-in for `shred -u` (macOS has none). Missing file: no-op.
    """
    try:
        size = os.path.getsize(path)
    except FileNotFoundError:
        return
    fd = os.open(path, os.O_WRONLY)
    try:
        for fill in (os.urandom(size), b"\x00" * size):
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, fill)
            os.fsync(fd)
    finally:
        os.close(fd)
    os.unlink(path)


def check_size(path: str) -> int:
    """The binary secret key file must be exactly SECRET_KEY_BYTES."""
    size = os.path.getsize(path)
    if size != SECRET_KEY_BYTES:
        raise SizeCheckError(
            f"{path} is {size} bytes, an ML-DSA-65 secret key is {SECRET_KEY_BYTES} bytes")
    if size > KMS_ENCRYPT_MAX_BYTES:  # pragma: no cover - 4032 < 4096, kept as a guard
        raise SizeCheckError(f"{path} is {size} bytes, KMS Encrypt takes at most "
                             f"{KMS_ENCRYPT_MAX_BYTES}")
    return size


def kms_encrypt_command(key_id: str, path: str) -> list[str]:
    return ["aws", "kms", "encrypt", "--key-id", key_id,
            "--plaintext", f"fileb://{path}",
            "--output", "text", "--query", "CiphertextBlob"]


def kms_encrypt(key_id: str, path: str, runner=subprocess.run) -> str:
    """Size check, then `aws kms encrypt ... fileb://path`. Returns base64 ciphertext."""
    check_size(path)
    proc = runner(kms_encrypt_command(key_id, path), capture_output=True, text=True,
                  timeout=120, check=False)
    if proc.returncode != 0:
        # stderr of the aws CLI names the error, never the plaintext.
        raise KmsEncryptError(f"aws kms encrypt exited {proc.returncode}: "
                              f"{(proc.stderr or '').strip()[:500]}")
    blob = (proc.stdout or "").strip()
    if not blob or blob == "None":
        raise KmsEncryptError("aws kms encrypt returned no CiphertextBlob")
    return blob


def encrypt_and_shred(key_id: str, out_dir: str, runner=subprocess.run) -> str:
    """Encrypt DIR/dilithium_secret_key.bin with KMS, write the ciphertext,
    and remove the plaintext in every case. Returns the ciphertext path."""
    secret_path = os.path.join(out_dir, SECRET_FILE)
    enc_path = os.path.join(out_dir, ENCRYPTED_FILE)
    try:
        blob = kms_encrypt(key_id, secret_path, runner=runner)
        fd = os.open(enc_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(blob + "\n")
        return enc_path
    finally:
        shred(secret_path)


def generate(out_dir: str) -> tuple[str, str, bytes]:
    """Generate a keypair, write both files. Returns (secret_path, public_path, pk)."""
    from app.crypto import dilithium
    sk, pk = dilithium.generate_keypair()
    if len(sk) != SECRET_KEY_BYTES or len(pk) != PUBLIC_KEY_BYTES:
        raise SizeCheckError(f"liboqs returned sk={len(sk)} pk={len(pk)} bytes, "
                             f"expected {SECRET_KEY_BYTES}/{PUBLIC_KEY_BYTES}")
    secret_path = os.path.join(out_dir, SECRET_FILE)
    public_path = os.path.join(out_dir, PUBLIC_FILE)
    write_secret_file(secret_path, sk)
    with open(public_path, "w") as f:
        f.write(pk.hex() + "\n")
    return secret_path, public_path, pk


def main(argv=None, runner=subprocess.run) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out-dir", required=True,
                        help="directory for the key files (created 0700 if missing)")
    parser.add_argument("--kms-key-id", default=None,
                        help="encrypt the secret key with this KMS key and remove the "
                             "plaintext file before exiting")
    args = parser.parse_args(argv)

    os.umask(0o077)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, mode=0o700, exist_ok=True)
    for name in (SECRET_FILE, ENCRYPTED_FILE):
        if os.path.exists(os.path.join(out_dir, name)):
            _err(f"{os.path.join(out_dir, name)} exists; refusing to overwrite a key")
            return EXIT_SETUP

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        secret_path, public_path, pk = generate(out_dir)
    except (RuntimeError, OSError) as e:
        # dilithium.generate_keypair() raises RuntimeError without native
        # liboqs; it never runs `import oqs` then (ops PQC-LIVE audit K4).
        # The secret file did not exist before (checked above), so whatever
        # is there now is this run's and goes.
        shred(os.path.join(out_dir, SECRET_FILE))
        _err(str(e))
        return EXIT_SIZE if isinstance(e, SizeCheckError) else EXIT_SETUP

    print("Algorithm: ML-DSA-65 (Dilithium3)", file=sys.stderr)
    print(f"Secret key: {SECRET_KEY_BYTES} raw bytes -> {secret_path} (0600)", file=sys.stderr)
    print(f"Public key: {len(pk)} bytes -> {public_path}", file=sys.stderr)
    print("DILITHIUM_PUBLIC_KEY_HEX=" + pk.hex())

    if not args.kms_key_id:
        print("Next: encrypt the .bin file with fileb:// (docs/pqc-liboqs-install.md) "
              "and shred it. Never commit it.", file=sys.stderr)
        return 0

    try:
        enc_path = encrypt_and_shred(args.kms_key_id, out_dir, runner=runner)
    except SizeCheckError as e:
        _err(f"{e}; plaintext removed")
        return EXIT_SIZE
    except (KmsEncryptError, OSError, subprocess.SubprocessError) as e:
        _err(f"{e}; plaintext removed")
        return EXIT_KMS
    print(f"Ciphertext -> {enc_path} (value of DILITHIUM_PRIVATE_KEY_ENCRYPTED); "
          f"plaintext {secret_path} removed", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
