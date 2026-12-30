import platform


if __name__ == "__main__":
    try:
        release = platform.freedesktop_os_release()
    except (AttributeError, OSError):
        raise SystemExit("Could not read OS release information (Python 3.10+ required).")

    if release.get("ID") != "ubuntu":
        raise SystemExit("This system is not running Ubuntu.")

    print(release["PRETTY_NAME"])
