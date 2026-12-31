import { Drawer, Fab } from "@mui/material";
import { styled } from "@mui/material/styles";
import LayersIcon from "@mui/icons-material/Layers";
import SearchIcon from "@mui/icons-material/Search";
import "ol/ol.css";
import React, { useEffect, useRef, useState } from "react";
import MapConfigAPI from "./api/MapConfigAPI";
import "./App.css";
import LayerSwitcher from "./components/LayerSwitcher";
import FeatureInfo from "./components/FeatureInfo";
import Map from "./common/Map";
import { Feature, IconSize, MapConfig, OverlayVisibility } from "./models";
import OngoingFetchInfo from "./components/OngoingFetchInfo";
import AddressInput from "./components/AddressInput";
import InspectBanner, { InspectStatus } from "./components/InspectBanner";
import { Address, convertToEPSG3879OL, getAddressSearchResults, getNameFromAddress } from "./common/AddressSearchUtils";
import {
  getDiffLayerIdentifierFromLayerIdentifier,
  getFeatureType,
  getInitialOverlayVisibility,
} from "./common/MapUtils";
import { clearInspectParams, getInspectParams, InspectParams, isValidInspectId } from "./common/inspectParams";

const drawerWidth = "400px";

const ICON_SCALE_STORAGE_KEY = "mapview_icon_scale";
const ICON_TYPE_STORAGE_KEY = "mapview_icon_type";
const ICON_SIZE_STORAGE_KEY = "mapview_icon_size";
const REAL_PLAN_DISTANCE_THRESHOLD_STORAGE_KEY = "real_plan_distance_threshold";
const SHOW_DIRECTION_STORAGE_KEY = "mapview_show_direction";
const SHOW_REAL_EXISTENCE_STORAGE_KEY = "mapview_show_real_existence";

interface InspectState {
  /** Overlay layer identifier from the URL */
  layer: string;
  status: InspectStatus;
}

interface DisplaySettings {
  iconScale: number;
  iconType: string;
  iconSize: IconSize;
  realPlanDistanceThreshold: number;
  showDirection: boolean;
  showRealExistence: boolean;
}

/**
 * Read icon, marker visibility and plan/real distance threshold settings saved in localStorage.
 * Missing or invalid values fall back to the map config defaults (threshold falls back to 0,
 * markers are shown).
 *
 * @returns Validated settings
 */
function loadSavedSettings(config: MapConfig): DisplaySettings {
  const savedScale = localStorage.getItem(ICON_SCALE_STORAGE_KEY);
  const savedType = localStorage.getItem(ICON_TYPE_STORAGE_KEY);
  const savedSize = localStorage.getItem(ICON_SIZE_STORAGE_KEY);
  const savedThreshold = localStorage.getItem(REAL_PLAN_DISTANCE_THRESHOLD_STORAGE_KEY);

  // Parse saved values
  const scale = savedScale ? Number.parseFloat(savedScale) : config.icon_scale;
  const type = savedType || config.icon_type;
  const size = savedSize ? Number.parseInt(savedSize, 10) : config.icon_size;
  const threshold = savedThreshold ? Number.parseFloat(savedThreshold) : 0;

  // Validate ranges and allowed values
  return {
    iconScale: !Number.isNaN(scale) && scale >= 0.01 && scale <= 2 ? scale : config.icon_scale,
    iconType: type === "svg" || type === "png" ? type : config.icon_type,
    iconSize: [32, 64, 128, 256].includes(size) ? (size as IconSize) : (config.icon_size as IconSize),
    realPlanDistanceThreshold: !Number.isNaN(threshold) && threshold >= 0 ? threshold : 0,
    // Shown unless explicitly turned off
    showDirection: localStorage.getItem(SHOW_DIRECTION_STORAGE_KEY) !== "false",
    showRealExistence: localStorage.getItem(SHOW_REAL_EXISTENCE_STORAGE_KEY) !== "false",
  };
}

/**
 * Save a setting to localStorage. A failed write (e.g. storage is full) is only logged, so that the setting
 * still takes effect for the current session.
 */
function saveSetting(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch (error) {
    console.error(`Saving setting ${key} failed:`, error);
  }
}

/**
 * Load and show the feature requested by the inspect URL parameters
 *
 * @returns The inspected feature, or null if the layer is unknown, the id is invalid or the feature was not found
 */
async function loadInspectedFeature(config: MapConfig, { layer, id }: InspectParams): Promise<Feature | null> {
  const layerExists = config.overlayConfig.layers.some(({ identifier }) => identifier === layer);
  if (!layerExists || !isValidInspectId(id)) {
    return null;
  }
  return Map.inspectFeature(layer, id);
}

const StyledSearchFab = styled(Fab)(() => ({
  position: "absolute",
  left: "50px",
  top: "16px",
  color: "white",
}));

const StyledLayersFab = styled(Fab)(() => ({
  position: "absolute",
  right: "16px",
  top: "16px",
  color: "white",
}));

const StyledDrawer = styled(Drawer)(() => ({
  width: drawerWidth,
  flexShrink: 0,
  "& .MuiDrawer-paper": {
    width: drawerWidth,
    boxSizing: "border-box",
  },
}));

const App = () => {
  const [open, setOpen] = useState<boolean>(false);
  const [openAddressSearch, setOpenAddressSearch] = useState<boolean>(false);
  const [mapConfig, setMapConfig] = useState<MapConfig | null>(null);
  const [features, setFeatures] = useState<Feature[]>([]);
  const [ongoingFeatureFetches, setOngoingFeatureFetches] = useState<Set<string>>(new Set());
  const [addressSearchResults, setAddressSearchResults] = useState<Address[]>([]);
  const [iconScale, setIconScale] = useState<number>(0.1);
  const [iconType, setIconType] = useState<string>("svg");
  const [iconSize, setIconSize] = useState<IconSize>(128);
  const [realPlanDistanceThreshold, setRealPlanDistanceThreshold] = useState<number>(0);
  const [showDirection, setShowDirection] = useState<boolean>(true);
  const [showRealExistence, setShowRealExistence] = useState<boolean>(true);
  const [visibleOverlays, setVisibleOverlays] = useState<OverlayVisibility>({});
  const [inspect, setInspect] = useState<InspectState | null>(null);
  // True while the inspected feature is loading; cleared if the user leaves inspect mode before it has loaded
  const inspectLoadingRef = useRef<boolean>(false);

  useEffect(() => {
    const mapId = "map";
    MapConfigAPI.getMapConfig().then(async (config: MapConfig) => {
      setMapConfig(config);
      setVisibleOverlays(getInitialOverlayVisibility(config.overlayConfig));

      const settings = loadSavedSettings(config);
      setIconScale(settings.iconScale);
      setIconType(settings.iconType);
      setIconSize(settings.iconSize);
      setRealPlanDistanceThreshold(settings.realPlanDistanceThreshold);
      setShowDirection(settings.showDirection);
      setShowRealExistence(settings.showRealExistence);

      // Apply loaded settings before the asynchronous initialization. The settings can already be changed
      // while the map is initializing, and applying them afterwards would overwrite those changes.
      Map.updateIconSettings(settings.iconScale, settings.iconType, settings.iconSize);
      Map.setRealPlanDistanceThreshold(settings.realPlanDistanceThreshold);
      Map.updateMarkerSettings(settings.showDirection, settings.showRealExistence);

      await Map.initialize(mapId, config);

      Map.registerFeatureInfoCallback((newFeatures: Feature[]) => setFeatures(newFeatures));
      Map.registerOngoingFeatureFetchesCallback((fetches: Set<string>) => {
        setOngoingFeatureFetches(new Set(fetches));
      });

      const inspectParams = getInspectParams(window.location.search);
      if (inspectParams) {
        inspectLoadingRef.current = true;
        const inspectedFeature = await loadInspectedFeature(config, inspectParams);
        if (!inspectLoadingRef.current) {
          // The user changed layers while the feature was loading
          return;
        }
        inspectLoadingRef.current = false;
        if (inspectedFeature) {
          // Opens FeatureInfo for the inspected feature
          setFeatures([inspectedFeature]);
        }
        setInspect({ layer: inspectParams.layer, status: inspectedFeature ? "found" : "notFound" });
      }
    });
  }, []);

  const handleSearch = async (address: string) => {
    const results: Address[] = await getAddressSearchResults(Map.getAddressSearchUrl(address));
    setAddressSearchResults(results);
  };

  const clearSearchResults = () => {
    setAddressSearchResults([]);
  };

  const handleSelect = (result: Address) => {
    if (result?.location?.coordinates) {
      const coordinates = convertToEPSG3879OL(result.location.coordinates);
      Map.clearSelectedAddressLayer();
      Map.markSelectedAddress(coordinates, getNameFromAddress(result) || "Address name not found");
      Map.centerToCoordinates(coordinates);
    } else {
      console.error("No valid coordinates found for selected address.");
    }
    setAddressSearchResults([]);
  };

  const removeFeatures = (removeLayerIdentifier: string) => {
    setFeatures((prev) =>
      // Keep the same array when there is nothing to remove
      prev.length === 0 ? prev : prev.filter((feature) => getFeatureType(feature) !== removeLayerIdentifier),
    );
  };

  const setOverlayVisibility = (layerIdentifier: string, visible: boolean) => {
    setVisibleOverlays((prev) => ({ ...prev, [layerIdentifier]: visible }));
    Map.setOverlayVisible(layerIdentifier, visible);
    if (!visible) {
      removeFeatures(layerIdentifier);
      Map.clearPlanRealDiffVectorLayer(getDiffLayerIdentifierFromLayerIdentifier(layerIdentifier));
      if (Object.keys(Map.getVisibleLayers()).length === 0 || Map.getHighlightFeatureType() === layerIdentifier) {
        Map.clearHighlightLayer();
      }
    }
  };

  const exitInspectMode = () => {
    inspectLoadingRef.current = false;
    Map.exitInspectMode();
    clearInspectParams();
    setInspect(null);
  };

  const handleOverlayVisibilityChange = (layerIdentifier: string, visible: boolean) => {
    // Any layer change by the user means they are back to normal use
    if (inspect || inspectLoadingRef.current) {
      exitInspectMode();
    }
    setOverlayVisibility(layerIdentifier, visible);
  };

  const handleInspectShowLayer = () => {
    if (!inspect) return;
    exitInspectMode();
    // View, highlight and FeatureInfo are kept; the inspected feature's own layer is turned on in its place
    setOverlayVisibility(inspect.layer, true);
  };

  const getInspectedLayerName = (layerIdentifier: string) =>
    mapConfig?.overlayConfig.layers.find(({ identifier }) => identifier === layerIdentifier)?.name ?? layerIdentifier;

  const handleIconScaleChange = (scale: number) => {
    setIconScale(scale);
    saveSetting(ICON_SCALE_STORAGE_KEY, scale.toString());
    Map.updateIconSettings(scale, iconType, iconSize);
  };

  const handleIconTypeChange = (type: string) => {
    setIconType(type);
    saveSetting(ICON_TYPE_STORAGE_KEY, type);
    Map.updateIconSettings(iconScale, type, iconSize);
  };

  const handleIconSizeChange = (size: IconSize) => {
    setIconSize(size);
    saveSetting(ICON_SIZE_STORAGE_KEY, size.toString());
    Map.updateIconSettings(iconScale, iconType, size);
  };

  const handleRealPlanDistanceThresholdChange = (threshold: number) => {
    setRealPlanDistanceThreshold(threshold);
    saveSetting(REAL_PLAN_DISTANCE_THRESHOLD_STORAGE_KEY, threshold.toString());
    Map.setRealPlanDistanceThreshold(threshold);
  };

  const handleShowDirectionChange = (show: boolean) => {
    setShowDirection(show);
    saveSetting(SHOW_DIRECTION_STORAGE_KEY, show.toString());
    Map.updateMarkerSettings(show, showRealExistence);
  };

  const handleShowRealExistenceChange = (show: boolean) => {
    setShowRealExistence(show);
    saveSetting(SHOW_REAL_EXISTENCE_STORAGE_KEY, show.toString());
    Map.updateMarkerSettings(showDirection, show);
  };

  const handleResetSettings = () => {
    if (!mapConfig) return;
    localStorage.removeItem(ICON_SCALE_STORAGE_KEY);
    localStorage.removeItem(ICON_TYPE_STORAGE_KEY);
    localStorage.removeItem(ICON_SIZE_STORAGE_KEY);
    localStorage.removeItem(REAL_PLAN_DISTANCE_THRESHOLD_STORAGE_KEY);
    localStorage.removeItem(SHOW_DIRECTION_STORAGE_KEY);
    localStorage.removeItem(SHOW_REAL_EXISTENCE_STORAGE_KEY);
    setIconScale(mapConfig.icon_scale);
    setIconType(mapConfig.icon_type);
    setIconSize(mapConfig.icon_size as IconSize);
    setRealPlanDistanceThreshold(0);
    Map.updateIconSettings(mapConfig.icon_scale, mapConfig.icon_type, mapConfig.icon_size as IconSize);
    Map.setRealPlanDistanceThreshold(0);
    setShowDirection(true);
    setShowRealExistence(true);
    Map.updateMarkerSettings(true, true);
  };

  return (
    <React.StrictMode>
      <div className="App">
        <div id="map" />
        {inspect && (
          <InspectBanner
            status={inspect.status}
            layerName={getInspectedLayerName(inspect.layer)}
            onShowLayer={handleInspectShowLayer}
            onClose={exitInspectMode}
          />
        )}
        {features.length > 0 && mapConfig && (
          <FeatureInfo
            features={features}
            mapConfig={mapConfig}
            onSelectFeatureShowPlan={(feature: Feature) => Map.showPlanOfRealDevice(feature, mapConfig)}
            onSelectFeatureHighLight={(feature: Feature) => Map.highlightFeature(feature)}
            onClose={() => {
              setFeatures([]);
              Map.clearPlanOfRealVectorLayer();
              Map.clearHighlightLayer();
            }}
          />
        )}
        <StyledSearchFab
          size="medium"
          color="primary"
          onClick={() => {
            Map.showSelectedAddressLayer(!openAddressSearch);
            setOpenAddressSearch(!openAddressSearch);
          }}
        >
          <SearchIcon />
        </StyledSearchFab>
        <StyledDrawer variant="persistent" anchor="left" open={openAddressSearch}>
          <AddressInput
            onClose={() => {
              Map.showSelectedAddressLayer(false);
              setOpenAddressSearch(false);
            }}
            onSearch={handleSearch}
            onSelect={handleSelect}
            clearResults={clearSearchResults}
            results={addressSearchResults}
          />
        </StyledDrawer>
        {ongoingFeatureFetches.size > 0 && (
          <OngoingFetchInfo layerIdentifiers={ongoingFeatureFetches}></OngoingFetchInfo>
        )}
        <StyledLayersFab size="medium" color="primary" onClick={() => setOpen(!open)}>
          <LayersIcon />
        </StyledLayersFab>
        <StyledDrawer variant="persistent" anchor="right" open={open}>
          {mapConfig && (
            <LayerSwitcher
              mapConfig={mapConfig}
              onClose={() => setOpen(false)}
              visibleOverlays={visibleOverlays}
              onOverlayVisibilityChange={handleOverlayVisibilityChange}
              iconScale={iconScale}
              iconType={iconType}
              iconSize={iconSize}
              realPlanDistanceThreshold={realPlanDistanceThreshold}
              showDirection={showDirection}
              showRealExistence={showRealExistence}
              onRealPlanDistanceThresholdChange={handleRealPlanDistanceThresholdChange}
              onIconScaleChange={handleIconScaleChange}
              onIconTypeChange={handleIconTypeChange}
              onIconSizeChange={handleIconSizeChange}
              onShowDirectionChange={handleShowDirectionChange}
              onShowRealExistenceChange={handleShowRealExistenceChange}
              onResetSettings={handleResetSettings}
            />
          )}
        </StyledDrawer>
      </div>
    </React.StrictMode>
  );
};

export default App;
