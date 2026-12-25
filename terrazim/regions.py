"""Built-in regional specifications, POIs, and LOS presets for TerraZIM."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RegionPoi:
    """Point of interest inside a TerraZIM region."""

    name: str
    lon: float
    lat: float
    category: str = "landmark"
    elev_m: float | None = None
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "lon": self.lon,
            "lat": self.lat,
            "category": self.category,
            "elev_m": self.elev_m,
            "notes": self.notes,
        }


@dataclass(frozen=True)
class RegionLosPreset:
    """Pre-configured Line-of-Sight (LOS) transect preset for the 3D viewer."""

    id: str
    label: str
    a: tuple[float, float]
    b: tuple[float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "a": [float(self.a[0]), float(self.a[1])],
            "b": [float(self.b[0]), float(self.b[1])],
        }


@dataclass(frozen=True)
class RegionSpec:
    """Complete build and viewer specification for a TerraZIM geographic region."""

    slug: str
    title: str
    bbox: tuple[float, float, float, float]
    center: tuple[float, float]
    default_zoom: float = 12.8
    pad_deg: float = 0.015
    chunk_deg: float = 0.15
    min_zoom: int = 8
    max_zoom: int = 13
    lidar_min_zoom: int = 14
    lidar_max_zoom: int = 15
    selective_lidar_slope_deg: float = 0.0
    pois: tuple[RegionPoi, ...] = field(default_factory=tuple)
    los_presets: tuple[RegionLosPreset, ...] = field(default_factory=tuple)
    default_mission_bbox: tuple[float, float, float, float] | None = None
    focal_uhd_bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self) -> None:
        w, s, e, n = self.bbox
        if w >= e or s >= n:
            raise ValueError(f"Invalid bbox for region {self.slug!r}: {self.bbox}")
        if self.chunk_deg <= 0:
            raise ValueError(f"chunk_deg must be > 0 for region {self.slug!r}")
        if self.default_mission_bbox is None:
            cw = w + (e - w) * 0.25
            cs = s + (n - s) * 0.25
            ce = e - (e - w) * 0.25
            cn = n - (n - s) * 0.25
            object.__setattr__(
                self,
                "default_mission_bbox",
                (round(cw, 4), round(cs, 4), round(ce, 4), round(cn, 4)),
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "title": self.title,
            "bbox": list(self.bbox),
            "center": list(self.center),
            "default_zoom": self.default_zoom,
            "pad_deg": self.pad_deg,
            "chunk_deg": self.chunk_deg,
            "min_zoom": self.min_zoom,
            "max_zoom": self.max_zoom,
            "lidar_min_zoom": self.lidar_min_zoom,
            "lidar_max_zoom": self.lidar_max_zoom,
            "selective_lidar_slope_deg": self.selective_lidar_slope_deg,
            "default_mission_bbox": list(self.default_mission_bbox) if self.default_mission_bbox else None,
            "focal_uhd_bbox": list(self.focal_uhd_bbox) if self.focal_uhd_bbox else None,
            "pois": [p.to_dict() for p in self.pois],
            "los_presets": [lp.to_dict() for lp in self.los_presets],
        }


_BUILTIN_REGIONS: tuple[RegionSpec, ...] = (
    RegionSpec(
        slug="us-ca-yosemite",
        title="Yosemite Valley",
        bbox=(-119.65, 37.70, -119.50, 37.78),
        center=(-119.585, 37.738),
        default_zoom=13.5,
        pad_deg=0.015,
        chunk_deg=0.15,
        default_mission_bbox=(-119.62, 37.72, -119.54, 37.76),
        pois=(
            RegionPoi("El Capitan", -119.6377, 37.7341, "summit_wall", 2307.0, "914m granite monolith on north side of Yosemite Valley."),
            RegionPoi("Half Dome", -119.5332, 37.7459, "summit", 2694.0, "Iconic granodiorite dome at eastern valley head."),
            RegionPoi("Upper Yosemite Falls", -119.5973, 37.7568, "waterfall_crest", 1978.0, "Brink of Upper Yosemite Fall overlooking Yosemite Village."),
            RegionPoi("Yosemite Village", -119.5897, 37.7486, "basecamp_hub", 1216.0, "Valley floor staging hub and SAR cache."),
            RegionPoi("Camp 4", -119.6025, 37.7418, "campground", 1218.0, "Historic climbers' walk-in camp."),
            RegionPoi("Glacier Point", -119.5734, 37.7276, "overlook", 2199.0, "South rim overlook ~975m above valley floor."),
            RegionPoi("Sentinel Dome", -119.5844, 37.7229, "summit", 2476.0, "360-degree granite dome on south rim; prime VHF/GMRS vantage."),
            RegionPoi("Mirror Lake", -119.5493, 37.7487, "water_feature", 1248.0, "Tenaya Canyon lake beneath Half Dome's northwest face."),
        ),
        los_presets=(
            RegionLosPreset(
                id="el_cap_half_dome",
                label="El Capitan -> Half Dome",
                a=(-119.6377, 37.7341),
                b=(-119.5332, 37.7459),
            ),
            RegionLosPreset(
                id="village_glacier_point",
                label="Yosemite Village -> Glacier Point",
                a=(-119.5885, 37.7485),
                b=(-119.5728, 37.7279),
            ),
        ),
    ),
    RegionSpec(
        slug="us-nc-pisgah",
        title="Pisgah National Forest & Looking Glass Rock, NC",
        bbox=(-82.90, 35.22, -82.68, 35.38),
        center=(-82.785, 35.300),
        default_zoom=13.2,
        pad_deg=0.015,
        chunk_deg=0.12,
        default_mission_bbox=(-82.82, 35.28, -82.75, 35.33),
        pois=(
            RegionPoi("Looking Glass Rock", -82.7931, 35.2977, "summit_wall", 1209.0, "Plutonic granite monolith overlooking Pisgah Ridge and Davidson River."),
            RegionPoi("Shining Rock", -82.8622, 35.3672, "summit", 1840.0, "High-elevation white quartz outcrop in Shining Rock Wilderness."),
            RegionPoi("Black Balsam Knob", -82.8746, 35.3278, "summit", 1894.0, "Treeless Appalachian bald along Art Loeb Trail; primary RF relay ridge."),
            RegionPoi("Cradle of Forestry", -82.7798, 35.3497, "basecamp_hub", 1002.0, "Historic forestry campus and Pink Beds valley staging area."),
            RegionPoi("Sliding Rock", -82.7874, 35.3143, "water_feature", 880.0, "Natural granite cascade along Looking Glass Creek."),
            RegionPoi("Moore Cove Falls", -82.7695, 35.3118, "waterfall_crest", 910.0, "15m free-falling waterfall in sheltered cove off US-276."),
            RegionPoi("Davidson River Campground", -82.7248, 35.2764, "campground", 665.0, "Primary Pisgah Ranger District basecamp near Brevard entrance."),
            RegionPoi("Brevard Ridge GMRS Repeater", -82.7420, 35.2450, "comms_repeater", 940.0, "Tactical GMRS / 2m SAR repeater covering Davidson River corridor."),
        ),
        los_presets=(
            RegionLosPreset(
                id="looking_glass_black_balsam",
                label="Looking Glass Rock -> Black Balsam Knob",
                a=(-82.7931, 35.2977),
                b=(-82.8746, 35.3278),
            ),
            RegionLosPreset(
                id="cradle_davidson",
                label="Cradle of Forestry -> Davidson River",
                a=(-82.7798, 35.3497),
                b=(-82.7248, 35.2764),
            ),
        ),
    ),
    RegionSpec(
        slug="us-co-front-range",
        title="Colorado Front Range",
        bbox=(-105.70, 39.85, -105.20, 40.35),
        center=(-105.45, 40.10),
        default_zoom=12.5,
        pad_deg=0.015,
        chunk_deg=0.15,
        default_mission_bbox=(-105.55, 40.00, -105.35, 40.15),
        pois=(
            RegionPoi("Longs Peak", -105.6151, 40.2549, "summit", 4346.0, "Northernmost 14er in the Rocky Mountain Front Range."),
            RegionPoi("Bear Peak", -105.2952, 39.9603, "summit", 2579.0, "Prominent Flatirons summit above Boulder."),
            RegionPoi("Chautauqua Park", -105.2830, 39.9986, "basecamp_hub", 1745.0, "Primary Flatirons trailhead and staging area."),
            RegionPoi("Flagstaff Mountain", -105.3075, 40.0017, "overlook", 2128.0, "Front Range overlook and VHF/UHF relay ridge."),
            RegionPoi("Eldorado Canyon", -105.2837, 39.9317, "summit_wall", 1840.0, "Steep sandstone climbing canyon along South Boulder Creek."),
            RegionPoi("Brainard Lake", -105.5764, 40.0789, "water_feature", 3155.0, "Subalpine basin below the Indian Peaks."),
        ),
        los_presets=(
            RegionLosPreset(
                id="flagstaff_bear_peak",
                label="Flagstaff Mountain -> Bear Peak",
                a=(-105.3075, 40.0017),
                b=(-105.2952, 39.9603),
            ),
            RegionLosPreset(
                id="brainard_longs_peak",
                label="Brainard Lake -> Longs Peak",
                a=(-105.5764, 40.0789),
                b=(-105.6151, 40.2549),
            ),
        ),
    ),
    RegionSpec(
        slug="us-ut-moab",
        title="Moab & Canyonlands",
        bbox=(-109.90, 38.45, -109.40, 38.80),
        center=(-109.60, 38.60),
        default_zoom=12.8,
        pad_deg=0.015,
        chunk_deg=0.15,
        default_mission_bbox=(-109.72, 38.53, -109.52, 38.66),
        pois=(
            RegionPoi("Delicate Arch", -109.4993, 38.7436, "landmark", 1425.0, "Freestanding Entrada Sandstone arch above Cache Valley."),
            RegionPoi("Dead Horse Point", -109.7406, 38.4706, "overlook", 1800.0, "600m gooseneck overlook above the Colorado River."),
            RegionPoi("Moab Valley", -109.5498, 38.5733, "basecamp_hub", 1227.0, "Colorado River valley logistics hub."),
            RegionPoi("Island in the Sky Visitor Center", -109.8211, 38.4596, "overlook", 1795.0, "High mesa rim commanding Canyonlands basins."),
            RegionPoi("Corona Arch", -109.6200, 38.5798, "landmark", 1310.0, "Sandstone arch along Bootlegger Canyon."),
        ),
        los_presets=(
            RegionLosPreset(
                id="dead_horse_island",
                label="Dead Horse Point -> Island in the Sky",
                a=(-109.7406, 38.4706),
                b=(-109.8211, 38.4596),
            ),
            RegionLosPreset(
                id="moab_delicate_arch",
                label="Moab Valley -> Delicate Arch",
                a=(-109.5498, 38.5733),
                b=(-109.4993, 38.7436),
            ),
        ),
    ),
    RegionSpec(
        slug="us-wy-tetons",
        title="Grand Teton Range",
        bbox=(-110.95, 43.65, -110.55, 43.95),
        center=(-110.76, 43.79),
        default_zoom=12.8,
        pad_deg=0.015,
        chunk_deg=0.15,
        default_mission_bbox=(-110.85, 43.72, -110.68, 43.82),
        pois=(
            RegionPoi("Grand Teton", -110.8024, 43.7412, "summit", 4199.0, "Highest peak of the Teton Range."),
            RegionPoi("Mount Moran", -110.7764, 43.8350, "summit", 3842.0, "Glaciated granite massif rising above Leigh Lake."),
            RegionPoi("Jenny Lake", -110.7297, 43.7654, "basecamp_hub", 2069.0, "Glacial lake and Cascade Canyon trailhead."),
            RegionPoi("Cascade Canyon", -110.7900, 43.7630, "landmark", 2450.0, "U-shaped glacial valley between Mount Owen and Teewinot."),
            RegionPoi("Signal Mountain", -110.5738, 43.8473, "overlook", 2354.0, "Isolated Jackson Hole summit and SAR comms vantage."),
        ),
        los_presets=(
            RegionLosPreset(
                id="jenny_lake_grand_teton",
                label="Jenny Lake -> Grand Teton",
                a=(-110.7297, 43.7654),
                b=(-110.8024, 43.7412),
            ),
            RegionLosPreset(
                id="signal_mtn_moran",
                label="Signal Mountain -> Mount Moran",
                a=(-110.5738, 43.8473),
                b=(-110.7764, 43.8350),
            ),
        ),
    ),
    RegionSpec(
        slug="us-ut-zion",
        title="Zion Canyon & Angels Landing, UT",
        bbox=(-113.02, 37.18, -112.88, 37.31),
        center=(-112.948, 37.265),
        default_zoom=13.8,
        pad_deg=0.015,
        chunk_deg=0.10,
        default_mission_bbox=(-112.97, 37.23, -112.92, 37.28),
        focal_uhd_bbox=(-112.956, 37.261, -112.940, 37.274),
        pois=(
            RegionPoi("Angels Landing", -112.9480, 37.2692, "summit_wall", 1765.0, "Iconic Navajo Sandstone fin rising 450m above Virgin River."),
            RegionPoi("Observation Point", -112.9404, 37.2784, "overlook", 1984.0, "East Rim overlook peering straight down onto Angels Landing."),
            RegionPoi("Scout Lookout", -112.9508, 37.2683, "trailhead", 1620.0, "West Rim saddle atop Walter's Wiggles switchbacks."),
            RegionPoi("The Watchman", -112.9504, 37.1843, "summit", 1995.0, "Towering Navajo Sandstone spire guarding South Entrance."),
            RegionPoi("Temple of Sinawava", -112.9477, 37.2852, "basecamp_hub", 1345.0, "Northern canyon trailhead entering The Narrows."),
            RegionPoi("Zion Lodge", -112.9565, 37.2504, "campground", 1299.0, "Central canyon valley hub along the North Fork Virgin River."),
            RegionPoi("Canyon Overlook", -112.9404, 37.2134, "overlook", 1610.0, "Pine Creek slot-canyon rim vantage above switchbacks."),
            RegionPoi("Zion Visitor Center", -112.9870, 37.2000, "basecamp_hub", 1219.0, "South Entrance Watchman staging area and SAR hub."),
        ),
        los_presets=(
            RegionLosPreset(
                id="angels_observation_pt",
                label="Angels Landing -> Observation Point",
                a=(-112.9480, 37.2692),
                b=(-112.9404, 37.2784),
            ),
            RegionLosPreset(
                id="lodge_watchman",
                label="Zion Lodge -> The Watchman",
                a=(-112.9565, 37.2504),
                b=(-112.9504, 37.1843),
            ),
        ),
    ),
    RegionSpec(
        slug="us-ut-bryce",
        title="Bryce Canyon Amphitheater, UT",
        bbox=(-112.23, 37.55, -112.11, 37.67),
        center=(-112.164, 37.624),
        default_zoom=14.0,
        pad_deg=0.015,
        chunk_deg=0.10,
        default_mission_bbox=(-112.19, 37.59, -112.14, 37.65),
        focal_uhd_bbox=(-112.171, 37.617, -112.156, 37.629),
        pois=(
            RegionPoi("Sunset Point", -112.1669, 37.6223, "overlook", 2438.0, "Classic Amphitheater rim overlooking Thor's Hammer and Wall Street."),
            RegionPoi("Sunrise Point", -112.1627, 37.6285, "overlook", 2441.0, "North amphitheater rim linking Queen's Garden into Silent City."),
            RegionPoi("Thor's Hammer", -112.1646, 37.6226, "landmark", 2355.0, "Balanced Claron Limestone hoodoo spire along Navajo Loop."),
            RegionPoi("Navajo Loop / Wall St", -112.1651, 37.6213, "landmark", 2310.0, "Sheer 150m slot-canyon switchbacks carved into orange fins."),
            RegionPoi("Inspiration Point", -112.1695, 37.6126, "overlook", 2470.0, "Multi-level terrace rim spanning Silent City hoodoo forest."),
            RegionPoi("Bryce Point", -112.1565, 37.6033, "overlook", 2529.0, "High southeast promontory with 270-degree amphitheater RF/visual LOS."),
            RegionPoi("Fairyland Point", -112.1463, 37.6499, "overlook", 2365.0, "Northern hoodoo ridge above Boat Mesa and Campbell Canyon."),
            RegionPoi("Bryce Visitor Center", -112.1697, 37.6401, "basecamp_hub", 2410.0, "Main Paunsaugunt Plateau hub and backcountry desk."),
        ),
        los_presets=(
            RegionLosPreset(
                id="bryce_pt_sunrise_pt",
                label="Bryce Point -> Sunrise Point",
                a=(-112.1565, 37.6033),
                b=(-112.1627, 37.6285),
            ),
            RegionLosPreset(
                id="inspiration_fairyland",
                label="Inspiration Point -> Fairyland Point",
                a=(-112.1695, 37.6126),
                b=(-112.1463, 37.6499),
            ),
        ),
    ),
    RegionSpec(
        slug="us-wa-olympic",
        title="Olympic Peninsula, WA",
        bbox=(-124.25, 47.45, -123.05, 48.10),
        center=(-123.65, 47.78),
        default_zoom=11.5,
        chunk_deg=0.25,
    ),
    RegionSpec(
        slug="us-ut-wasatch",
        title="Wasatch Range, UT",
        bbox=(-111.95, 40.35, -111.35, 40.95),
        center=(-111.65, 40.65),
        default_zoom=11.8,
        chunk_deg=0.25,
    ),
    # West State Wave
    RegionSpec(slug="us-ca", title="California", bbox=(-124.48, 32.53, -114.13, 42.01), center=(-119.50, 37.25), default_zoom=7.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-co", title="Colorado", bbox=(-109.06, 36.99, -102.04, 41.00), center=(-105.55, 39.00), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-wa", title="Washington", bbox=(-124.85, 45.54, -116.92, 49.00), center=(-120.85, 47.30), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-or", title="Oregon", bbox=(-124.70, 41.99, -116.46, 46.29), center=(-120.55, 44.15), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ut", title="Utah", bbox=(-114.05, 36.99, -109.04, 42.00), center=(-111.55, 39.50), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-mt", title="Montana", bbox=(-116.05, 44.36, -104.04, 49.00), center=(-110.05, 46.70), default_zoom=7.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-id", title="Idaho", bbox=(-117.24, 41.99, -111.04, 49.00), center=(-114.15, 45.50), default_zoom=7.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-wy", title="Wyoming", bbox=(-111.06, 40.99, -104.05, 45.01), center=(-107.55, 43.00), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-az", title="Arizona", bbox=(-114.82, 31.33, -109.04, 37.00), center=(-111.90, 34.15), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-nm", title="New Mexico", bbox=(-109.05, 31.33, -103.00, 37.00), center=(-106.00, 34.15), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-nv", title="Nevada", bbox=(-120.01, 35.00, -114.04, 42.00), center=(-117.00, 38.50), default_zoom=7.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    # East State Wave
    RegionSpec(slug="us-nc", title="North Carolina", bbox=(-84.32, 33.84, -75.46, 36.59), center=(-79.90, 35.20), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-va", title="Virginia", bbox=(-83.68, 36.54, -75.24, 39.47), center=(-79.45, 38.00), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-wv", title="West Virginia", bbox=(-82.64, 37.20, -77.72, 40.64), center=(-80.20, 38.90), default_zoom=7.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-tn", title="Tennessee", bbox=(-90.31, 34.98, -81.65, 36.68), center=(-86.00, 35.80), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ny", title="New York", bbox=(-79.76, 40.50, -71.86, 45.02), center=(-75.80, 42.75), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-pa", title="Pennsylvania", bbox=(-80.52, 39.72, -74.69, 42.27), center=(-77.60, 41.00), default_zoom=7.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-nh-vt-me", title="Northern New England (VT/NH/ME)", bbox=(-73.44, 42.70, -66.95, 47.46), center=(-70.20, 45.10), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ga", title="Georgia", bbox=(-85.61, 30.36, -80.84, 35.00), center=(-83.20, 32.68), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    # Central & Midwest State Wave
    RegionSpec(slug="us-nd", title="North Dakota", bbox=(-104.05, 45.93, -96.55, 49.00), center=(-100.30, 47.46), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-sd", title="South Dakota", bbox=(-104.06, 42.48, -96.44, 45.95), center=(-100.25, 44.21), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ne", title="Nebraska", bbox=(-104.06, 40.00, -95.31, 43.01), center=(-99.68, 41.50), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ks", title="Kansas", bbox=(-102.05, 36.99, -94.59, 40.01), center=(-98.32, 38.50), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-mn", title="Minnesota", bbox=(-97.24, 43.50, -89.49, 49.38), center=(-93.36, 46.44), default_zoom=7.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ia", title="Iowa", bbox=(-96.64, 40.37, -90.14, 43.50), center=(-93.39, 41.93), default_zoom=7.4, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-mo", title="Missouri", bbox=(-95.77, 35.99, -89.10, 40.62), center=(-92.43, 38.30), default_zoom=7.3, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-wi", title="Wisconsin", bbox=(-92.89, 42.49, -86.80, 47.08), center=(-89.84, 44.78), default_zoom=7.3, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-il", title="Illinois", bbox=(-91.51, 36.97, -87.49, 42.51), center=(-89.50, 39.74), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-in", title="Indiana", bbox=(-88.10, 37.77, -84.78, 41.76), center=(-86.44, 39.76), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-oh", title="Ohio", bbox=(-84.82, 38.40, -80.52, 41.98), center=(-82.67, 40.19), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-mi", title="Michigan", bbox=(-90.42, 41.70, -82.41, 48.20), center=(-86.41, 44.95), default_zoom=7.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    # South & Gulf State Wave
    RegionSpec(slug="us-tx-west", title="West Texas & Panhandle", bbox=(-106.65, 28.90, -99.50, 36.50), center=(-103.07, 32.70), default_zoom=6.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-tx-east", title="East & Central Texas", bbox=(-99.55, 25.84, -93.51, 36.50), center=(-96.53, 31.17), default_zoom=6.6, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ok", title="Oklahoma", bbox=(-103.00, 33.62, -94.43, 37.00), center=(-98.71, 35.31), default_zoom=7.3, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ar", title="Arkansas", bbox=(-94.62, 33.00, -89.64, 36.50), center=(-92.13, 34.75), default_zoom=7.5, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-la", title="Louisiana", bbox=(-94.04, 28.93, -88.82, 33.02), center=(-91.43, 30.97), default_zoom=7.4, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ms", title="Mississippi", bbox=(-91.66, 30.17, -88.10, 35.00), center=(-89.88, 32.58), default_zoom=7.4, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-al", title="Alabama", bbox=(-88.47, 30.19, -84.89, 35.01), center=(-86.68, 32.60), default_zoom=7.4, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-fl", title="Florida", bbox=(-87.63, 24.50, -80.03, 31.00), center=(-83.83, 27.75), default_zoom=6.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-sc", title="South Carolina", bbox=(-83.35, 32.03, -78.54, 35.22), center=(-80.94, 33.62), default_zoom=7.6, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ky", title="Kentucky", bbox=(-89.57, 36.50, -81.96, 39.15), center=(-85.76, 37.82), default_zoom=7.4, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    # Mid-Atlantic & Southern New England State Wave
    RegionSpec(slug="us-md-de-dc", title="Maryland, Delaware & DC", bbox=(-79.49, 37.91, -75.05, 39.72), center=(-77.27, 38.81), default_zoom=7.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-nj", title="New Jersey", bbox=(-75.56, 38.93, -73.89, 41.36), center=(-74.72, 40.14), default_zoom=8.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ma-ct-ri", title="Southern New England (MA/CT/RI)", bbox=(-73.73, 40.98, -69.93, 42.89), center=(-71.83, 41.93), default_zoom=7.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    # Hawaii & Alaska Wave
    RegionSpec(slug="us-hi", title="Hawaii", bbox=(-160.30, 18.85, -154.75, 22.30), center=(-157.52, 20.57), default_zoom=7.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ak-southcentral", title="Alaska Southcentral & Denali", bbox=(-156.50, 57.50, -140.50, 64.50), center=(-148.50, 61.00), default_zoom=6.0, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ak-southeast", title="Alaska Southeast & Inside Passage", bbox=(-140.60, 54.60, -129.95, 60.50), center=(-135.27, 57.55), default_zoom=6.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ak-interior-west", title="Alaska Interior, Brooks Range & West", bbox=(-168.10, 58.00, -141.00, 71.40), center=(-154.55, 64.70), default_zoom=5.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-ak-aleutians", title="Alaska Peninsula & Aleutians", bbox=(-179.90, 51.20, -156.40, 57.60), center=(-168.15, 54.40), default_zoom=5.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    # Canada Regional Wave (v1 native z8-z13 Copernicus 30m; see MULTI_REGION_SPEC.md Section 8 for HRDEM/ArcticDEM upgrade path)
    RegionSpec(slug="ca-bc", title="British Columbia, Canada", bbox=(-139.06, 48.30, -114.03, 60.00), center=(-126.54, 54.15), default_zoom=5.4, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    RegionSpec(slug="ca-ab", title="Alberta & Canadian Rockies", bbox=(-120.00, 49.00, -110.00, 60.00), center=(-115.00, 54.50), default_zoom=5.8, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    RegionSpec(slug="ca-sk-mb", title="Saskatchewan & Manitoba", bbox=(-110.00, 49.00, -89.00, 60.00), center=(-99.50, 54.50), default_zoom=5.4, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    RegionSpec(slug="ca-on", title="Ontario, Canada", bbox=(-95.16, 41.68, -74.34, 56.86), center=(-84.75, 49.27), default_zoom=5.2, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    RegionSpec(slug="ca-qc", title="Quebec, Canada", bbox=(-79.76, 44.99, -57.10, 62.58), center=(-68.43, 53.78), default_zoom=5.2, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    RegionSpec(slug="ca-atlantic", title="Atlantic Canada (NB/NS/PE/NL)", bbox=(-69.05, 43.37, -52.62, 60.38), center=(-60.83, 51.87), default_zoom=5.4, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    RegionSpec(slug="ca-yt-nt", title="Yukon & Northwest Territories", bbox=(-141.00, 60.00, -102.00, 70.00), center=(-121.50, 65.00), default_zoom=5.0, chunk_deg=1.0, lidar_min_zoom=14, lidar_max_zoom=13, selective_lidar_slope_deg=0.0),
    # CONUS Mega-Regions
    RegionSpec(slug="us-conus-nw", title="CONUS Northwest", bbox=(-124.85, 41.99, -104.04, 49.00), center=(-114.45, 45.50), default_zoom=5.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-conus-sw", title="CONUS Southwest", bbox=(-124.48, 31.33, -102.04, 42.01), center=(-113.25, 36.65), default_zoom=5.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-conus-central", title="CONUS Central Plains", bbox=(-104.05, 25.84, -89.50, 49.00), center=(-96.80, 37.40), default_zoom=5.2, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-conus-ne", title="CONUS Northeast & Appalachia", bbox=(-89.50, 36.50, -66.95, 47.46), center=(-78.20, 42.00), default_zoom=5.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
    RegionSpec(slug="us-conus-se", title="CONUS Southeast", bbox=(-89.50, 24.50, -75.46, 36.50), center=(-82.50, 30.50), default_zoom=5.8, chunk_deg=0.50, selective_lidar_slope_deg=8.0),
)

REGIONS: dict[str, RegionSpec] = {spec.slug: spec for spec in _BUILTIN_REGIONS}


def get_region(slug: str) -> RegionSpec:
    """Return the registered `RegionSpec` for `slug`, raising `KeyError` if unknown."""
    if slug not in REGIONS:
        available = ", ".join(sorted(REGIONS))
        raise KeyError(f"Unknown region {slug!r}. Available regions: {available}")
    return REGIONS[slug]


def list_regions() -> list[RegionSpec]:
    """Return all registered `RegionSpec` definitions in deterministic order."""
    return list(_BUILTIN_REGIONS)
