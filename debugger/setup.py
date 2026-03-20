from pathlib import Path

from setuptools import find_packages, setup


README = Path(__file__).resolve().parent / "README.md"


setup(
    name="autoscope-debugger",
    version="0.1.0",
    description="Command-driven binary-search debugger for Python projects.",
    long_description=README.read_text(encoding="utf-8"),
    long_description_content_type="text/markdown",
    python_requires=">=3.8",
    py_modules=["agent"],
    packages=find_packages(include=["autoscope_debugger", "autoscope_debugger.*"]),
    extras_require={
        "kimi": ["openai>=1.30.0"],
    },
    entry_points={
        "console_scripts": [
            "autoscope-debugger=autoscope_debugger.cli:main",
        ]
    },
)
