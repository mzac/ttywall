"""A fake HAMQSL solar XML feed (synthetic values). GET only."""

from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

XML = """<?xml version="1.0" encoding="utf-8"?>
<solar>
  <solardata>
    <source url="https://www.hamqsl.com/solar.html">N0NBH</source>
    <updated> 19 Dec 2026 1200 GMT</updated>
    <solarflux>142</solarflux>
    <aindex>8</aindex>
    <kindex>3</kindex>
    <kindexnt>No Report</kindexnt>
    <xray>C2.3</xray>
    <sunspots>96</sunspots>
    <heliumline>135.0</heliumline>
    <protonflux>12</protonflux>
    <electonflux>1500</electonflux>
    <aurora>2</aurora>
    <normalization>1.99</normalization>
    <latdegree>67.5</latdegree>
    <solarwind>412.5</solarwind>
    <magneticfield>-3.1</magneticfield>
    <calculatedconditions>
      <band name="80m-40m" time="day">Fair</band>
      <band name="30m-20m" time="day">Good</band>
      <band name="17m-15m" time="day">Good</band>
      <band name="12m-10m" time="day">Poor</band>
      <band name="80m-40m" time="night">Good</band>
      <band name="30m-20m" time="night">Fair</band>
      <band name="17m-15m" time="night">Poor</band>
      <band name="12m-10m" time="night">Poor</band>
    </calculatedconditions>
    <calculatedvhfconditions>
      <phenomenon name="vhf-aurora" location="northern_hemi">Band Closed</phenomenon>
      <phenomenon name="E-Skip" location="europe">Band Closed</phenomenon>
    </calculatedvhfconditions>
    <geomagfield>Quiet</geomagfield>
    <signalnoise>S0-S1</signalnoise>
    <fof2>No Report</fof2>
    <muffactor>No Report</muffactor>
    <muf>No Report</muf>
  </solardata>
</solar>
"""


class FakeHamqsl(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.xml = XML
        self.status = 200

    def count(self) -> int:
        return sum(1 for _, p in self.requests if p.split("?")[0] == "/solarxml.php")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.path != "/solarxml.php":
            return web.Response(status=404)
        if self.status != 200:
            return web.Response(status=self.status)
        return web.Response(text=self.xml, content_type="text/xml")
