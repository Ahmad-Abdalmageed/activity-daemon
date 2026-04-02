from setuptools import setup, find_packages

setup(
    name="activity-daemon",
    version="1.0.0",
    description="Background daemon that auto-logs GitHub PRs, PR reviews, and Slack Huddles",
    packages=find_packages(),
    python_requires=">=3.10",
    install_requires=[
        "click>=8.1",
        "pyyaml>=6.0",
        "requests>=2.31",
        "psutil>=5.9",
    ],
    entry_points={
        "console_scripts": [
            "activity-daemon=activity_daemon.cli:main",
        ],
    },
)
