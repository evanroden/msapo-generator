"""Start the local text reader (Tesseract) so that a shared server can finish a page."""
import os
import subprocess


def run_tesseract(picture, *options, timeout):
    """Read one picture, given as the bytes of its file, and return the finished process.

    Left alone, Tesseract starts four threads, whatever OMP_NUM_THREADS says, and they wait for
    each other in busy loops. Where the server has less than four processors to itself a page then
    takes several times as long, or reaches its time limit without any text.
    """
    return subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", *options], input=picture,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False,
                          env={**os.environ, "OMP_THREAD_LIMIT": "1"})
