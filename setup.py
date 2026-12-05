from setuptools import find_packages, setup

setup(
    name="pc-optimizer",
    version="1.5.5",
    description="Cross-platform gaming resource allocator, hardware power management, and benchmarking suite",
    long_description=open("README.md", encoding="utf-8").read(),
    long_description_content_type="text/markdown",
    author="BarnsL",
    author_email="252321079+BarnsL@users.noreply.github.com",
    url="https://github.com/BarnsL/pc-optimizer",
    packages=find_packages(),
    include_package_data=True,
    install_requires=[
        "psutil>=5.9.0",
        "pystray>=0.19.0",
        "pillow>=10.0.0",
        "tkinterdnd2>=0.4.3,<0.5",
    ],
    entry_points={
        "console_scripts": [
            "pc-optimizer=pc_optimizer.cli:main",
            "pc-optimizer-gui=pc_optimizer.app:main",
            "pc-optimizer-crew=pc_optimizer.crew:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "Operating System :: Microsoft :: Windows",
        "Operating System :: POSIX :: Linux",
        "Operating System :: MacOS",
    ],
    python_requires=">=3.10",
)
