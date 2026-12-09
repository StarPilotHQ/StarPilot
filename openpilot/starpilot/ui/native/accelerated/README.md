# Hardware-accelerated Raylib

The integrated renderer uses this backend on connected high-resolution DSI panels. The compact renderer continues to use the Raylib backend installed by AGNOS.

The EGL/DRM extension is from the AArch64 comma-deps-raylib 6.0.0.1.post106 wheel previously used by StarPilot. The wheel SHA-256 is cfcfd422e36caa47b7cf6a315653a40be2dde87a419637bd87d917ec3b13dec3. The included ABI3 extension SHA-256 is ff00932fda473433d60f2ce7f9aaf1b5c0bf4852af4dd9f35a3d9e99e8a4cc18. Upstream Raylib is at https://github.com/commaai/raylib. License notices accompany the extension.

The matching StarPilot adapter uses the source in ../raylib_extra.cc, built against the post106 native graphics API. Its SHA-256 is 7a7a542fd7b5ddbcfc7fb3029eb8280052f663bb577bb66522eb47ddb51232ef.
