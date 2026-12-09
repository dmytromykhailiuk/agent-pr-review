CODES = (
    "bad_url",
    "unsupported_host",
    "gh_missing",
    "gh_auth",
    "aws_missing",
    "aws_auth",
    "pr_not_found",
    "vloop_missing",
    "fetch_failed",
    "sha_missing",
    "bad_verdict",
    "workdir_missing",
)


class PrReviewError(Exception):
    def __init__(self, code, message):
        if code not in CODES:
            raise ValueError(f"unknown error code: {code!r}")
        super().__init__(message)
        self.code = code
        self.message = message

    def to_dict(self):
        return {"error": self.code, "message": self.message}


class CommandError(Exception):
    def __init__(self, cmd, returncode, stdout="", stderr="", missing=False):
        self.cmd = list(cmd)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.missing = missing
        detail = stderr.strip() or stdout.strip() or f"exit {returncode}"
        super().__init__(f"{' '.join(self.cmd[:3])} failed: {detail}")
