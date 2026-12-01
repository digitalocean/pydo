# ------------------------------------
# Copyright (c) DigitalOcean.
# Licensed under the Apache-2.0 License.
# ------------------------------------
"""The Agent Sandbox spec helpers that make requests (async): ``Image.build`` and ``Image.list``."""

from typing import Optional

from pydo.sandbox._spec import ImageBase

from .templates import Pages, Template


class Image(ImageBase):
    """What a sandbox boots from. See :class:`pydo.sandbox._spec.ImageBase` for the sources."""

    async def build(
        self,
        name: str,
        *,
        base_template: Optional[str] = None,
        timeout: float = 600.0,
        poll_interval: float = 2.0,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Template:
        """Saves a registry image as a named template and waits for the build.

        Raises :class:`~pydo.sandbox.BuildError` if it fails. Only
        ``Image.from_registry(ref)`` with no builder steps can build today.
        """
        self.check_buildable()
        template = await Template.create(
            name=name,
            source_oci_ref=self.ref,
            base_template=base_template,
            token=token,
            api_url=api_url,
        )
        try:
            return await template.wait_until_ready(
                timeout=timeout, poll_interval=poll_interval
            )
        except BaseException:
            await template.close()
            raise

    @staticmethod
    def list(
        *,
        limit: Optional[int] = None,
        next_token: Optional[str] = None,
        token: Optional[str] = None,
        api_url: Optional[str] = None,
    ) -> Pages:
        """The team's saved images (templates). ``async for`` over it."""
        return Template.list(
            limit=limit, next_token=next_token, token=token, api_url=api_url
        )
