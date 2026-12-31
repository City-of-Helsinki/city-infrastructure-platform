import OLMap from "ol/Map";
import Projection from "ol/proj/Projection";
import Collection from "ol/Collection";
import Control from "ol/control/Control";
import MousePosition from "ol/control/MousePosition";
import { createStringXY } from "ol/coordinate";
import ScaleLine from "ol/control/ScaleLine";
import { defaults as defaultControls, OverviewMap } from "ol/control";
import View from "ol/View";
import { Feature, IconSize, Layer, LayerConfig, MapConfig, buildIconUrl } from "../models";
import ImageLayer from "ol/layer/Image";
import TileLayer from "ol/layer/Tile";
import LayerGroup from "ol/layer/Group";
import WMTS, { optionsFromCapabilities } from "ol/source/WMTS";
import WMTSCapabilities from "ol/format/WMTSCapabilities";
import WMTSTileGrid from "ol/tilegrid/WMTS";
import GeoJson from "ol/format/GeoJSON";
import VectorLayer from "ol/layer/Vector";
import VectorSource, { VectorSourceEvent } from "ol/source/Vector";
import { Circle, Fill, Stroke, Style, Text } from "ol/style";
import { Pixel } from "ol/pixel";
import { MapBrowserEvent, Feature as OlFeature } from "ol";
import { Geometry, LineString, Point } from "ol/geom";
import { buildWFSQuery, getDistanceBetweenFeatures, getUnderlyingLayerFeatures, isFeatureADevice } from "./functions";
import { FeatureLike } from "ol/Feature";
import { Cluster } from "ol/source";
import BaseObject from "ol/Object";
import { Extent, getCenter } from "ol/extent";
import {
  getAddressMarkerStyle,
  getDiffLayerIdentifier,
  getDiffLayerIdentifierFromFeature,
  getFeatureType,
  getHighlightStyle,
  getSinglePointStyle,
  isCoordinateInsideFeature,
} from "./MapUtils";
import Static from "ol/source/ImageStatic";
import { bboxPolygon, booleanIntersects, union, featureCollection } from "@turf/turf";
import { Feature as TurfFeature, Polygon as TurfPolygon, MultiPolygon as TurfMultiPolygon, BBox } from "geojson";
import { buildAddressSearchQuery } from "./AddressSearchUtils";

export enum ClusterColor {
  Real = "#6f9edc",
  Plan = "#afdd7e",
  PlanWithoutReal = "#e78982",
}

type TurfPolygonFeature = TurfFeature<TurfPolygon | TurfMultiPolygon>;

/**
 * View fit options used when zooming to an inspected feature.
 * Bottom padding leaves room for the FeatureInfo card, top padding for the inspect banner.
 */
const INSPECT_FIT_MAX_ZOOM = 10;
const INSPECT_FIT_PADDING = [80, 80, 320, 80];
const INSPECT_FIT_DURATION = 1000;

type DeviceDistanceMap = {
  [id: string]: {
    id: string;
    distance: number;
  };
};

// The internal structure may vary wildly, but we only care about the Identifier
type WMTSLayer = { Identifier: string };

function debounce<This, Args extends unknown[]>(
  func: (this: This, ...args: Args) => void,
  wait: number,
): (this: This, ...args: Args) => void {
  let timeout: ReturnType<typeof setTimeout> | null = null;

  return function (this: This, ...args: Args): void {
    const context = this; // eslint-disable-line @typescript-eslint/no-this-alias
    const later = () => {
      timeout = null;
      func.apply(context, args);
    };
    if (timeout !== null) {
      clearTimeout(timeout);
    }
    timeout = setTimeout(later, wait);
  };
}

class Map {
  /**
   * Projection code used by the map
   */
  private projectionCode = "EPSG:3879";
  /**
   * Openlayers Map instance
   */
  private map: OLMap;
  /**
   * OpenLayers overviewmap
   */
  private overViewMap: OverviewMap;
  /**
   * Current visible basemap
   */
  private visibleBasemap: string;
  /**
   * GeoJSON parser
   */
  private geojsonFormat = new GeoJson();
  /**
   * Available basemap layers
   */
  private basemapLayers: { [identifier: string]: TileLayer<WMTS> } = {};
  /**
   * Available clustered overlay layers
   */
  private clusteredOverlayLayers: { [identifier: string]: VectorLayer<VectorSource> } = {};
  /**
   * Available non-clustered overlay layers
   */
  private nonClusteredOverlayLayers: { [identifier: string]: VectorLayer<VectorSource> } = {};
  /**
   * Layers for drawing difference lines between reals and plans
   */
  private planRealDiffVectorLayers: { [identifier: string]: VectorLayer<VectorSource> } = {};

  /**
   * A layer to draw plan of selected feature (from FeatureInfo)
   */
  private planOfRealVectorLayer: VectorLayer<VectorSource>;

  /**
   * A layer to draw highlighted feature (when active in FeatureInfo dialog)
   */
  private highLightedFeatureLayer: VectorLayer<VectorSource>;

  /**
   * A layer to draw the single feature shown in inspect mode (opened from a Django admin edit page)
   */
  private inspectedFeatureLayer: VectorLayer<VectorSource>;

  /**
   * Resolves the in-flight inspectFeature promise with null when inspect mode is exited before the feature has loaded
   */
  private cancelPendingInspect: (() => void) | null = null;

  /**
   * A layer to draw selected address marker
   */
  private selectedAddressFeatureLayer: VectorLayer<VectorSource>;

  /**
   * Callback function to process features returned from GetFeatureInfo requests
   *
   * @param features Features returned from GetFeatureInfo requests
   */
  private featureInfoCallback: (features: Feature[]) => void = () => {};

  /**
   * Callback function to handle showing of features being loaded
   */
  private ongoingFeatureFetchesCallback: (fetches: Set<string>) => void = () => {};
  /**
   *  Array to store ongoing feature fetches
   */
  private readonly ongoingFeatureFetches: Set<string> = new Set();

  /**
   * mapConfig passed to this instance
   */
  private mapConfig: MapConfig;

  /**
   * Icon settings overrides (null means use mapConfig defaults)
   */
  private iconScaleOverride: number | null = null;
  private iconTypeOverride: string | null = null;
  private iconSizeOverride: IconSize | null = null;

  /**
   * Marker settings: whether direction arrows and markers of plans without a real are drawn on features
   */
  private showDirection: boolean = true;
  private showRealExistence: boolean = true;

  /**
   * Threshold (in meters) to filter out short real-plan difference lines
   */
  private realPlanDistanceThreshold: number = 0;

  /**
   * Maps real/plan devices to their counterparts, along with the distance.
   */

  private devicePairAndDistanceMap: DeviceDistanceMap = {};

  /**
   * Stores bounding box polygons from areas from which data has already been fetched.
   * This array might grow as the user explores the map, intersecting area will be merged.
   */
  private fetchedAreaPolygons: { [identifier: string]: TurfFeature<TurfPolygon | TurfMultiPolygon>[] } = {};

  /**
   * Debounce time before data fetch is initiated after move event
   */
  private readonly getFeaturesDebounceTime = 1000;

  /**
   * Initialize the map with given configurations
   *
   * @param target The id of the element on which the map will be mounted
   * @param mapConfig Configurations for the map
   */
  async initialize(target: string, mapConfig: MapConfig) {
    const { basemapConfig, overlayConfig, overviewConfig } = mapConfig;
    this.mapConfig = mapConfig;

    const basemapLayerGroup = await this.createBasemapLayerGroup(basemapConfig);
    const clusteredOverlayLayerGroup = this.createClusteredOverlayLayerGroup(mapConfig);
    const nonClusteredOverlayLayerGroup = this.createNonClusteredOverlayLayerGroup(mapConfig);
    this.planOfRealVectorLayer = Map.createPlanOfRealVectorLayer();
    this.highLightedFeatureLayer = Map.createHighLightLayer();
    this.inspectedFeatureLayer = Map.createInspectedFeatureLayer();
    this.selectedAddressFeatureLayer = Map.createSelectedAddressLayer();
    const planRealDiffVectorLayerGroup = this.createPlanRealDiffVectorLayerGroup(mapConfig);

    const resolutions = [256, 128, 64, 32, 16, 8, 4, 2, 1, 0.5, 0.25, 0.125, 0.0625];
    const projection = this.getProjection();
    const view = new View({
      projection,
      center: this.getDefaulViewCenter(),
      zoom: 5,
      resolutions,
      extent: projection.getExtent(),
    });

    this.map = new OLMap({
      target: target,
      layers: [
        basemapLayerGroup,
        clusteredOverlayLayerGroup,
        nonClusteredOverlayLayerGroup,
        planRealDiffVectorLayerGroup,
        // Above all overlays but below the highlight, so the highlight stays visible on the inspected feature
        this.inspectedFeatureLayer,
        this.highLightedFeatureLayer,
        this.planOfRealVectorLayer,
        this.selectedAddressFeatureLayer,
      ],
      controls: this.getControls(),
      view,
    });
    this.highLightedFeatureLayer.setVisible(true);
    this.selectedAddressFeatureLayer.setVisible(true);
    this.overViewMap = new OverviewMap({
      className: "ol-overviewmap",
      layers: [
        new ImageLayer({
          source: new Static({
            url: overviewConfig["imageUrl"],
            imageExtent: overviewConfig["imageExtent"],
          }),
        }),
      ],
      collapsed: false,
      view: new View({
        extent: overviewConfig["imageExtent"],
        showFullExtent: true,
        resolutions: [128],
      }),
    });
    this.map.addControl(this.overViewMap);

    this.setupMapClickHandlers(overlayConfig);
    // for fetching data on all layers after move or zoom
    this.map.on("moveend", debounce(this.updateVisibleLayers.bind(this), this.getFeaturesDebounceTime));
  }

  /**
   * Setup map click handlers for feature selection
   */
  private setupMapClickHandlers(overlayConfig: LayerConfig) {
    /**
     * Return all features that exist in the position that user clicked the map
     * This is ran once per visible layer
     */
    async function getFeatureFromLayer(layer: VectorLayer<VectorSource>, pixel: Pixel) {
      // Get features from clicked pixel
      return await layer.getFeatures(pixel).then((features) => {
        if (features.length) {
          // `features` always contains zero or only one Feature
          const clusterFeature = features[0];
          // Only get features are devices, ignore any non-device features such as lines between real and plan
          const clusterFeatures = clusterFeature.get("features");
          if (clusterFeatures !== undefined && clusterFeatures.length) {
            // Add `app_name` property to all features inside the `clusterFeature`
            (clusterFeature as BaseObject).set(
              "features",
              clusterFeatures.map((feature: Feature) => {
                const featureType: string = feature["id_"].split(".")[0];
                const feature_layer = overlayConfig["layers"].find((l: Layer) => l.identifier === featureType);
                feature["app_name"] = feature_layer ? feature_layer["app_name"] : "traffic_control";
                return feature;
              }),
            );
          }
        }
        return features;
      });
    }

    /**
     * Whether a feature of an overlay layer is shown, i.e. not hidden by the plan/real distance threshold
     */
    const isFeatureShownOnLayer = (layer: VectorLayer<VectorSource>, feature: FeatureLike): boolean => {
      if (layer.getSource() instanceof Cluster) {
        return feature.get("features")?.some((f: FeatureLike) => this.isFeatureVisible(f)) ?? false;
      }
      return this.isFeatureVisible(feature);
    };

    const getFeaturesFromLayer = async (
      layer: VectorLayer<VectorSource>,
      event: MapBrowserEvent,
      checkVisibility: boolean = true,
    ) => {
      /**
       * Getting features by pixel returns just the topmost one from a single layer, so coordinate check needs to be done
       * separately.
       * Return features from event coordinate and pixel.
       * Filter out duplicate feature, as in some cases same feature is found from both.
       * `checkVisibility` false skips the plan/real distance filter (the inspected feature is always drawn).
       */
      // Get features from clicked coordinate
      const at_coordinate = getUnderlyingLayerFeatures(layer).filter((feature) => {
        // Don't allow selecting hidden features
        if (checkVisibility && !isFeatureShownOnLayer(layer, feature)) return false;

        const geometry = feature.getGeometry();
        return isCoordinateInsideFeature(event.coordinate, geometry);
      });

      // get feature from pixel, filter out the ones already from coordinate
      const at_pixel = (await getFeatureFromLayer(layer, event.pixel)).filter((pixel_feat) => {
        return !at_coordinate?.map((coord_feat) => coord_feat.getId()).includes(pixel_feat.getId());
      });
      return [...(at_coordinate || []), ...at_pixel];
    };

    this.map.on("singleclick", (event) => {
      const layers = {
        ...this.clusteredOverlayLayers,
        ...this.nonClusteredOverlayLayers,
      };
      const visibleLayers = Object.values(layers).filter((layer) => layer.getVisible());
      const layerFeatures = visibleLayers.map((layer) => getFeaturesFromLayer(layer, event));
      // The inspected feature is on its own layer, outside the overlays
      if (getUnderlyingLayerFeatures(this.inspectedFeatureLayer).length > 0) {
        layerFeatures.push(getFeaturesFromLayer(this.inspectedFeatureLayer, event, false));
      }

      if (layerFeatures.length > 0) {
        Promise.all(layerFeatures)
          .then((features) => {
            const transformedFeatures = features
              .filter((f) => f.length > 0)
              .map((feature) => {
                if (feature.length && feature[0].get("features")) {
                  return feature[0].get("features");
                } else {
                  return feature;
                }
              });
            if (transformedFeatures.length > 0) {
              this.featureInfoCallback(transformedFeatures.flat());
            }
          })
          .catch((error) => console.error("Failed to get features at the clicked location", error));
      }
    });
  }

  /**
   * Rebuilds the cache of which Plan features should be hidden based on the current threshold.
   */
  private updateDistancesMapping() {
    const allLayers = { ...this.clusteredOverlayLayers, ...this.nonClusteredOverlayLayers };

    for (const [identifier, layer] of Object.entries(allLayers)) {
      if (!identifier.includes("real")) {
        continue;
      }
      const realFeatures = getUnderlyingLayerFeatures(layer);
      for (const real of realFeatures) {
        if (!real || typeof real.get !== "function") {
          console.log(`Unexpected real type ${typeof real}:`, real);
          continue;
        }

        const realId = real.get("id");
        const planId = real.get("device_plan_id");
        const distance = real.get("distance_to_plan");
        if (planId && typeof distance === "number") {
          this.devicePairAndDistanceMap[realId] = { id: planId, distance };
          this.devicePairAndDistanceMap[planId] = { id: realId, distance };
        }
      }
    }

    // Force a visual refresh on all layers
    Object.values(allLayers).forEach((layer) => {
      const source = layer.getSource();

      // Force the Cluster source to rebuild its clusters using the updated visibility map
      if (source instanceof Cluster) {
        (source as Cluster).refresh();
      }
      layer.changed();
    });
  }

  /**
   * Determines if a specific Feature (Real or Plan) should be visible on the map
   */
  private isFeatureVisible(feature: FeatureLike): boolean {
    if (!isFeatureADevice(feature)) return true; // Non-device plans should never be hidden by this check
    if (this.realPlanDistanceThreshold === 0) return true; // If we don't have a minimum distance, always show
    if (feature.get("real_count") === 0) return true; // Plan without a real, always show

    // Show only items with a valid distance equal or greater to the threshold
    const featureId = feature.get("id");
    if (featureId in this.devicePairAndDistanceMap) {
      const { distance } = this.devicePairAndDistanceMap[featureId];
      return typeof distance === "number" && distance >= this.realPlanDistanceThreshold;
    }

    return false;
  }

  /**
   * Fetch new bounding box data for all visible layers
   */
  private updateVisibleLayers() {
    const allLayers = {
      ...this.clusteredOverlayLayers,
      ...this.nonClusteredOverlayLayers,
    };

    for (const [identifier, layer] of Object.entries(allLayers)) {
      if (layer.getVisible()) {
        const isClustered = identifier in this.clusteredOverlayLayers;
        this.getAndAddFeaturesFromBoundingBox(identifier, isClustered);
      }
    }
  }

  /**
   * Draw a line to planRealDiffVectorLayer between two features
   */
  drawLineBetweenFeatures(feature1: Feature | FeatureLike, feature2: Feature | FeatureLike) {
    const location1 = feature1.getProperties().geometry.getFlatCoordinates();
    const location2 = feature2.getProperties().geometry.getFlatCoordinates();

    if (!this.isFeatureVisible(feature1 as FeatureLike) || !this.isFeatureVisible(feature2 as FeatureLike)) {
      return;
    }

    const lineString = new LineString([location1, location2]);
    const olFeature = new OlFeature({
      geometry: lineString,
      name: "Line",
    });
    const diffLayerIdentifier = getDiffLayerIdentifierFromFeature(feature1, this.mapConfig.overlayConfig);
    if (diffLayerIdentifier) {
      this.planRealDiffVectorLayers[diffLayerIdentifier]?.getSource()?.addFeature(olFeature);
    }
  }

  /**
   * Show a plan object of the selected real device on map
   *
   * @param feature Target feature of which the plan/real device will be shown
   * @param mapConfig
   */
  async showPlanOfRealDevice(feature: Feature, { overlayConfig }: MapConfig): Promise<number | undefined> {
    // NOTE (2026-10-14 thiago)
    // big code smell in this method method, it's called showPlanOfRealDevice but it may return a distance?
    // I plugged unresolved promise paths here incidentally in my pursuit of better type declarations of our
    // typescript, but I won't be the function beyond this. Fixing it probably mean stripping away some of
    // its functionality and moving some of its logic to the user code of this method in FeatureInfo
    const planId = feature.getProperties().device_plan_id;

    if (!planId) {
      this.clearPlanOfRealVectorLayer();
      return;
    }

    // Find selected Real device's Plan layer's config
    const featureType = feature["id_"].split(".")[0].replace("real", "plan");
    const feature_layer = overlayConfig["layers"].find((l) => l.identifier === featureType);
    if (!feature_layer) return;

    const url = this.getWfsUrl(feature_layer.identifier, "id", planId, true);
    if (!url) return;

    const vectorSource = new VectorSource({ format: this.geojsonFormat, url });

    this.planOfRealVectorLayer.setSource(vectorSource);

    // Fetch feature's Plan from WFS API if it exists
    return new Promise((resolve) => {
      vectorSource.on("featuresloadend", (featureEvent) => {
        const features = featureEvent.features;
        if (features && features.length > 0) {
          this.drawLineBetweenFeatures(feature, features[0]);
          // Return distance between Real and Plan
          resolve(getDistanceBetweenFeatures(feature, features[0]));
        } else {
          resolve(undefined); // Request succeeded, but no data
        }
      });

      vectorSource.on("featuresloaderror", () => {
        resolve(undefined); // Request failed
      });
    });
  }

  /**
   *
   * @param feature Target feature to be highlighted
   */
  highlightFeature(feature: Feature) {
    this.clearHighlightLayer();
    const olFeature = new OlFeature({
      geometry: feature.getProperties().geometry,
      name: "HiglightedFeature",
      featureType: getFeatureType(feature),
    });

    // A style function, so that the highlight follows display setting changes
    this.highLightedFeatureLayer.setStyle(() =>
      getHighlightStyle(feature, this.getCurrentMapConfig(), this.showDirection),
    );
    this.highLightedFeatureLayer.getSource()?.addFeature(olFeature);
  }

  /**
   * Load a single feature from WFS and show it alone on the map ("inspect mode").
   * The feature is styled like its overlay layer, highlighted and the view is fitted to it.
   *
   * @param identifier Overlay layer identifier (WFS TYPENAME) of the feature
   * @param id Primary key of the feature
   * @returns The loaded feature, or null if the layer is unknown, the feature was not found or loading failed
   */
  inspectFeature(identifier: string, id: string): Promise<Feature | null> {
    const layerConfig = this.mapConfig.overlayConfig.layers.find((l) => l.identifier === identifier);
    const url = layerConfig ? this.getWfsUrl(identifier, "id", id, true) : undefined;
    if (!layerConfig || !url) {
      return Promise.resolve(null);
    }

    const vectorSource = new VectorSource({ format: this.geojsonFormat, url });
    this.inspectedFeatureLayer.setSource(vectorSource);

    return new Promise((resolve) => {
      // The source may never load if it is replaced before the layer renders, so exiting resolves the promise
      this.cancelPendingInspect = () => resolve(null);

      vectorSource.once("featuresloadend", (featureEvent: VectorSourceEvent) => {
        const olFeature = featureEvent.features?.[0];
        // Inspect mode may have been exited (source replaced) while the request was in flight
        if (!olFeature || this.inspectedFeatureLayer.getSource() !== vectorSource) {
          resolve(null);
          return;
        }
        resolve(this.showInspectedFeature(olFeature, layerConfig));
      });

      vectorSource.once("featuresloaderror", () => {
        resolve(null);
      });
    });
  }

  /**
   * Leave inspect mode by removing the inspected feature from the map. Highlight is kept.
   * A feature still loading is discarded and its inspectFeature promise resolves with null.
   */
  exitInspectMode() {
    this.cancelPendingInspect?.();
    this.cancelPendingInspect = null;
    // Replace the source instead of clearing it: clearing a URL source would make it load the feature again
    this.inspectedFeatureLayer.setSource(new VectorSource());
  }

  /**
   * Show a loaded feature on the inspect layer, highlight it and fit the view to it.
   *
   * @param olFeature Feature to show
   * @param layerConfig Config of the overlay layer the feature belongs to
   * @returns The feature with `app_name` set, for FeatureInfo
   */
  private showInspectedFeature(olFeature: OlFeature<Geometry>, layerConfig: Layer): Feature {
    const source = this.inspectedFeatureLayer.getSource();
    if (source && !source.hasFeature(olFeature)) {
      source.addFeature(olFeature);
    }
    this.inspectedFeatureLayer.setStyle((feature: FeatureLike) =>
      this.getOverlayFeatureStyle(feature, layerConfig.use_traffic_sign_icons),
    );

    // Same app_name handling as in the map click handler, needed for the admin edit link in FeatureInfo
    const feature = olFeature as unknown as Feature;
    feature.app_name = layerConfig.app_name ?? "traffic_control";

    this.highlightFeature(feature);
    this.fitViewToFeature(olFeature);
    return feature;
  }

  /**
   * Fit the view to the extent of a feature's geometry (works for points, lines and polygons)
   */
  private fitViewToFeature(feature: OlFeature<Geometry>) {
    const geometry = feature.getGeometry();
    if (!geometry) {
      return;
    }
    this.map.getView().fit(geometry.getExtent(), {
      maxZoom: INSPECT_FIT_MAX_ZOOM,
      padding: INSPECT_FIT_PADDING,
      duration: INSPECT_FIT_DURATION,
    });
  }

  /**
   *
   */
  getHighlightFeatureType() {
    const features = getUnderlyingLayerFeatures(this.highLightedFeatureLayer);
    // there is always 0 or 1 highlighted features
    if (features.length > 0) {
      return features[0].getProperties().featureType;
    }
  }

  /**
   *
   */
  markSelectedAddress(coords: [number, number], address: string) {
    const olFeature = new OlFeature({
      geometry: new Point(coords),
      name: "selectedAddress",
    });
    this.selectedAddressFeatureLayer.setStyle(getAddressMarkerStyle(address));
    this.selectedAddressFeatureLayer.getSource()?.addFeature(olFeature);
  }

  showAllPlanAndRealDifferences(realLayer: VectorLayer<VectorSource>, planLayer: VectorLayer<VectorSource>) {
    const realFeatures = getUnderlyingLayerFeatures(realLayer);
    const planFeatures = getUnderlyingLayerFeatures(planLayer);

    if (realFeatures !== undefined && planFeatures !== undefined) {
      if (realFeatures.length && planFeatures.length) {
        const byPlanId = Object.fromEntries(
          planFeatures.map((pf) => {
            return [pf.get("id"), pf];
          }),
        );
        for (const realFeature of realFeatures) {
          const device_plan_id = realFeature.get("device_plan_id");
          if (device_plan_id) {
            const planFeature = byPlanId[device_plan_id];
            if (planFeature) {
              this.drawLineBetweenFeatures(realFeature, planFeature);
            }
          }
        }
      }
    }
  }

  handleShowAllPlanAndRealDifferences() {
    // Clear existing difference lines to prevent duplicates piling up
    Object.values(this.planRealDiffVectorLayers).forEach((layer) => {
      layer.getSource()?.clear();
    });

    // Get only visible layers
    const visibleLayers = this.getVisibleLayers();

    for (const [identifier, layer] of Object.entries(visibleLayers)) {
      // Check if real layer and its plan layer are both visible
      if (identifier.includes("real") && identifier.replace("real", "plan") in visibleLayers) {
        this.showAllPlanAndRealDifferences(layer, visibleLayers[identifier.replace("real", "plan")]);
      }
    }
  }
  getVisibleLayers() {
    return Object.fromEntries(
      Object.entries({ ...this.clusteredOverlayLayers, ...this.nonClusteredOverlayLayers }).filter(([, layer]) =>
        layer.getVisible(),
      ),
    );
  }

  /**
   * Update the threshold and trigger a redraw of difference lines
   */
  setRealPlanDistanceThreshold(threshold: number) {
    this.realPlanDistanceThreshold = threshold;
    this.updateDistancesMapping();
    this.handleShowAllPlanAndRealDifferences();
  }

  private static createHighLightLayer() {
    const highLightLayerSource = new VectorSource({});
    return new VectorLayer({
      source: highLightLayerSource,
    });
  }

  private static createInspectedFeatureLayer() {
    return new VectorLayer({
      source: new VectorSource({}),
    });
  }

  private static createSelectedAddressLayer() {
    const selectedAddressSource = new VectorSource({});
    return new VectorLayer({
      source: selectedAddressSource,
    });
  }

  private static createPlanRealDiffVectorLayer() {
    const planRealDiffVectorLayerSource = new VectorSource({});
    return new VectorLayer({
      source: planRealDiffVectorLayerSource,
      // Point style
      style: new Style({
        image: new Circle({
          radius: 6,
          fill: new Fill({
            color: "#F20",
          }),
          stroke: new Stroke({
            color: "#222",
            width: 1,
          }),
        }),
        // Line style
        stroke: new Stroke({
          color: "#222",
          width: 4,
        }),
      }),
    });
  }

  private static createPlanOfRealVectorLayer() {
    const planOfRealVectorLayerSource = new VectorSource({});
    return new VectorLayer({
      source: planOfRealVectorLayerSource,
      // Point style
      style: new Style({
        image: new Circle({
          radius: 6,
          fill: new Fill({
            color: "#F20",
          }),
          stroke: new Stroke({
            color: "#222",
            width: 1,
          }),
        }),
      }),
    });
  }

  registerFeatureInfoCallback(fn: (features: Feature[]) => void) {
    this.featureInfoCallback = fn;
  }

  registerOngoingFeatureFetchesCallback(fn: (fetches: Set<string>) => void) {
    this.ongoingFeatureFetchesCallback = fn;
  }

  setVisibleBasemap(basemap: string) {
    // there can be only one visible base
    this.basemapLayers[this.visibleBasemap].setVisible(false);
    this.visibleBasemap = basemap;
    this.basemapLayers[this.visibleBasemap].setVisible(true);
  }

  setOverlayVisible(overlayIdentifier: string, visible: boolean) {
    if (overlayIdentifier in this.clusteredOverlayLayers) {
      if (visible) {
        this.getAndAddFeaturesFromBoundingBox(overlayIdentifier, true);
      }
      this.clusteredOverlayLayers[overlayIdentifier].setVisible(visible);
    } else {
      if (visible) {
        this.getAndAddFeaturesFromBoundingBox(overlayIdentifier, false);
      }
      this.nonClusteredOverlayLayers[overlayIdentifier].setVisible(visible);
    }

    // Instantly update difference lines to reflect the new visibility state
    this.updateDistancesMapping();
    this.handleShowAllPlanAndRealDifferences();
  }

  getWfsUrl(overlayIdentifier: string, filterId?: string, filterValue?: string, ignoreBbox?: boolean) {
    const urlBuildResult = buildWFSQuery(
      overlayIdentifier,
      ignoreBbox ? undefined : this.fetchedAreaPolygons[overlayIdentifier],
      filterId,
      filterValue,
      ignoreBbox ? undefined : this.getCurrentBoundingBox(),
    );
    if (urlBuildResult) {
      return this.mapConfig.overlayConfig.sourceUrl + `?${urlBuildResult}`;
    } else {
      return undefined;
    }
  }

  getAndAddFeaturesFromBoundingBox(overlayIdentifier: string, isClustered: boolean) {
    const wfsUrl = this.getWfsUrl(overlayIdentifier);
    if (!wfsUrl) {
      // nothing to fetch
      return;
    }

    const tempSource = isClustered ? this.createClusterSource(wfsUrl) : this.createNonClusteredSource(wfsUrl);
    const tempVectorSource = isClustered ? (tempSource as Cluster).getSource() : tempSource;
    if (!tempVectorSource) {
      return;
    }

    this.ongoingFeatureFetches.add(overlayIdentifier);
    this.ongoingFeatureFetchesCallback(this.ongoingFeatureFetches);

    const tempLayer = this.createTemporaryFetchLayer(tempVectorSource);
    this.map.addLayer(tempLayer);

    tempVectorSource.once("featuresloadend", (featureEvent: VectorSourceEvent) => {
      this.handleFeaturesLoaded(featureEvent.features || [], overlayIdentifier, isClustered);
      this.map.removeLayer(tempLayer);
      this.ongoingFeatureFetches.delete(overlayIdentifier);
      this.ongoingFeatureFetchesCallback(this.ongoingFeatureFetches);
    });
  }

  /**
   * Create a temporary invisible layer for fetching features
   */
  private createTemporaryFetchLayer(source: VectorSource): VectorLayer<VectorSource> {
    return new VectorLayer({
      source: source,
      visible: true,
      style: new Style({
        fill: new Fill({ color: "rgba(0, 0, 0, 0)" }),
        stroke: new Stroke({ color: "rgba(0, 0, 0, 0)" }),
      }),
    });
  }

  /**
   * Handle loaded features and add them to the appropriate layer
   */
  private handleFeaturesLoaded(features: OlFeature<Geometry>[], overlayIdentifier: string, isClustered: boolean) {
    if (!features || features.length === 0) {
      return;
    }

    const layer = isClustered
      ? this.clusteredOverlayLayers[overlayIdentifier]
      : this.nonClusteredOverlayLayers[overlayIdentifier];

    const existingSource = layer.getSource();
    if (existingSource) {
      this.addFeaturesToExistingSource(existingSource, features, isClustered);
    } else {
      this.setNewSourceWithFeatures(layer, features, isClustered);
    }

    this.addFetchedArea(overlayIdentifier, this.getCurrentBoundingBox());
    this.updateDistancesMapping();
    this.handleShowAllPlanAndRealDifferences();
  }

  /**
   * Add features to an existing layer source
   */
  private addFeaturesToExistingSource(
    existingSource: VectorSource<OlFeature<Geometry>>,
    features: OlFeature<Geometry>[],
    isClustered: boolean,
  ) {
    const targetVectorSource = isClustered ? (existingSource as Cluster).getSource() : existingSource;
    if (targetVectorSource) {
      targetVectorSource.addFeatures(features);
    }
  }

  /**
   * Set a new source with features on a layer
   */
  private setNewSourceWithFeatures(
    layer: VectorLayer<VectorSource>,
    features: OlFeature<Geometry>[],
    isClustered: boolean,
  ) {
    if (isClustered) {
      const newVectorSource = new VectorSource({ features: features });
      const newClusterSource = new Cluster({
        distance: 40,
        source: newVectorSource,
        geometryFunction: this.clusterGeometryFunction,
        createCluster: this.createCluster,
      });
      layer.setSource(newClusterSource);
    } else {
      const newSource = new VectorSource({ features: features });
      layer.setSource(newSource);
    }
    layer.changed();
  }

  /**
   * Checks if two polygons intersect and attempts to merge them.
   * @param mergedPolygon The polygon to merge with.
   * @param existingPolygon The existing polygon to check for intersection.
   * @returns An array containing the merged polygon if successful, otherwise returns the existing polygon.
   */
  attemptMerge(mergedPolygon: TurfPolygonFeature, existingPolygon: TurfPolygonFeature): TurfPolygonFeature[] {
    // Check for invalid geometry before performing the union.
    if (!mergedPolygon?.geometry || !existingPolygon?.geometry) {
      console.error("Skipping union due to invalid input geometry.", mergedPolygon, existingPolygon);
      return [existingPolygon]; // Return original to prevent data loss.
    }

    try {
      const unionResult = union(featureCollection([mergedPolygon, existingPolygon]));
      return unionResult ? [unionResult] : [existingPolygon];
    } catch (e) {
      console.error("Error during polygon union. Keeping the original polygon.", e);
      return [existingPolygon];
    }
  }

  /**
   * Iterates through existing polygons and merges them with a new polygon if they intersect.
   * @param newPolygon The new polygon to merge.
   * @param existingPolygons The array of existing polygons.
   * @returns An object containing the final merged polygon and the list of non-intersecting polygons.
   */
  mergeIntersectingPolygons(
    newPolygon: TurfPolygonFeature,
    existingPolygons: TurfPolygonFeature[],
  ): { mergedPolygon: TurfPolygonFeature; nonIntersecting: TurfPolygonFeature[]; wasMerged: boolean } {
    let mergedPolygon = newPolygon;
    let wasMerged = false;
    const nonIntersecting: TurfPolygonFeature[] = [];

    for (const existingPolygon of existingPolygons) {
      if (booleanIntersects(mergedPolygon, existingPolygon)) {
        const unionResults = this.attemptMerge(mergedPolygon, existingPolygon);
        mergedPolygon = unionResults[0];
        wasMerged = true;
      } else {
        nonIntersecting.push(existingPolygon);
      }
    }

    return { mergedPolygon, nonIntersecting, wasMerged };
  }

  /**
   * Adds a new fetched area polygon to the cache, merging it with any intersecting polygons.
   * @param layerIdentifier The identifier for the layer.
   * @param fetchedBbox The bounding box of the newly fetched area.
   */
  addFetchedArea(layerIdentifier: string, fetchedBbox: Extent) {
    // Use a guard clause for early return if there's no layer identifier
    if (!layerIdentifier) {
      console.error("No layer identifier provided.");
      return;
    }

    // Initialize the array if it doesn't exist
    this.fetchedAreaPolygons[layerIdentifier] = this.fetchedAreaPolygons[layerIdentifier] || [];

    const newTurfPolygon = bboxPolygon(fetchedBbox as BBox);

    const { mergedPolygon, nonIntersecting, wasMerged } = this.mergeIntersectingPolygons(
      newTurfPolygon as TurfPolygonFeature,
      this.fetchedAreaPolygons[layerIdentifier],
    );

    // Update the cache with the final merged polygon and the non-intersecting ones
    this.fetchedAreaPolygons[layerIdentifier] = [...nonIntersecting, mergedPolygon];

    this.logMergeStatus(layerIdentifier, wasMerged);
  }

  /**
   * Logs the status of the polygon merge.
   * @param layerIdentifier The identifier for the layer.
   * @param wasMerged Indicates if a merge occurred.
   */
  private logMergeStatus(layerIdentifier: string, wasMerged: boolean) {
    if (wasMerged) {
      console.log(`Merged fetched polygons for layer '${layerIdentifier}'.`);
    } else {
      console.log(`Added new polygon to layer '${layerIdentifier}'.`);
    }
    console.log(
      `Total polygons for '${layerIdentifier}': ${this.fetchedAreaPolygons[layerIdentifier].length}`,
      this.fetchedAreaPolygons[layerIdentifier],
    );
  }

  /**
   * This is called from settings in LayerSwitcher to show or hide all difference layers
   * @param visible
   * @param identifier
   */
  setPlanRealDiffVectorLayersVisible(visible: boolean) {
    Object.values(this.planRealDiffVectorLayers).forEach((layer) => layer.setVisible(visible));

    if (visible) {
      this.handleShowAllPlanAndRealDifferences();
    }
  }

  clearPlanRealDiffVectorLayer(identifier: string) {
    if (identifier) {
      this.planRealDiffVectorLayers[identifier]?.getSource()?.clear();
    }
  }

  clearPlanOfRealVectorLayer() {
    this.planOfRealVectorLayer.getSource()?.clear();
  }

  clearHighlightLayer() {
    this.highLightedFeatureLayer.getSource()?.clear();
  }

  clearSelectedAddressLayer() {
    this.selectedAddressFeatureLayer.getSource()?.clear();
  }

  showSelectedAddressLayer(show: boolean) {
    this.selectedAddressFeatureLayer.setVisible(show);
  }

  applyProjectFilters(overlayConfig: LayerConfig, projectId: string) {
    const { sourceUrl } = overlayConfig;
    const filter_field = "responsible_entity_name";
    // Override layer source to apply the filter
    for (const [identifier, layer] of Object.entries({
      ...this.clusteredOverlayLayers,
      ...this.nonClusteredOverlayLayers,
    })) {
      // Make sure filter can be applied to the layer
      // atleast for now everyhing is just loaded within the current bbox, not exclusion
      const layer_config = overlayConfig["layers"].find((l) => l.identifier === identifier);
      if (layer_config !== undefined && layer_config.filter_fields!.includes(filter_field)) {
        const clusterSource = this.createClusterSource(
          sourceUrl + `?${buildWFSQuery(identifier, undefined, filter_field, projectId, this.getCurrentBoundingBox())}`,
        );
        layer.setSource(clusterSource);
      }
    }
  }

  centerToCoordinates(coords: Array<number>) {
    this.map.once("moveend", () => {
      this.updateVisibleLayers();
    });
    this.map.getView().animate({
      center: coords,
      zoom: 10,
      duration: 2000,
    });
  }

  getAddressSearchUrl(address: string) {
    const searchUrlWithParams = buildAddressSearchQuery(address);
    return `${this.mapConfig.address_search_base_url}?${searchUrlWithParams}`;
  }

  /**
   * Get the current icon scale (override or mapConfig default)
   */
  private getCurrentIconScale(): number {
    return this.iconScaleOverride ?? this.mapConfig.icon_scale;
  }

  /**
   * Get the current icon type (override or mapConfig default)
   */
  private getCurrentIconType(): string {
    return this.iconTypeOverride ?? this.mapConfig.icon_type;
  }

  /**
   * Get the current icon size (override or mapConfig default)
   */
  private getCurrentIconSize(): IconSize {
    return this.iconSizeOverride ?? (this.mapConfig.icon_size as IconSize);
  }

  /**
   * Get the current icon URL with current settings applied
   */
  private getCurrentIconUrl(): string {
    return buildIconUrl(this.mapConfig.traffic_sign_icons_url, this.getCurrentIconType(), this.getCurrentIconSize());
  }

  /**
   * Get a MapConfig with current icon setting overrides applied
   */
  private getCurrentMapConfig(): MapConfig {
    return {
      ...this.mapConfig,
      traffic_sign_icons_url: this.getCurrentIconUrl(),
      icon_scale: this.getCurrentIconScale(),
      icon_type: this.getCurrentIconType(),
      icon_size: this.getCurrentIconSize(),
    };
  }

  /**
   * Update icon settings and refresh all layers
   */
  updateIconSettings(iconScale: number, iconType: string, iconSize: IconSize) {
    this.iconScaleOverride = iconScale;
    this.iconTypeOverride = iconType;
    this.iconSizeOverride = iconSize;
    this.redrawFeatureLayers();
  }

  /**
   * Update marker settings and refresh all layers
   */
  updateMarkerSettings(showDirection: boolean, showRealExistence: boolean) {
    this.showDirection = showDirection;
    this.showRealExistence = showRealExistence;
    this.redrawFeatureLayers();
  }

  /**
   * Re-render all layers whose feature styles depend on the display settings
   */
  private redrawFeatureLayers() {
    const allLayers = { ...this.clusteredOverlayLayers, ...this.nonClusteredOverlayLayers };
    Object.values(allLayers).forEach((layer) => {
      layer.changed();
    });

    // Also update highlighted feature layer if it has features
    if (getUnderlyingLayerFeatures(this.highLightedFeatureLayer).length) {
      this.highLightedFeatureLayer.changed();
    }
    if (getUnderlyingLayerFeatures(this.inspectedFeatureLayer).length) {
      this.inspectedFeatureLayer.changed();
    }
  }

  /**
   * Style of a single (non-clustered) overlay feature with the current icon settings
   */
  private getOverlayFeatureStyle(feature: FeatureLike, useTrafficSignIcons: boolean) {
    const iconUrl = this.getCurrentIconUrl();
    const iconScale = this.getCurrentIconScale();
    const iconType = this.getCurrentIconType();
    return getSinglePointStyle(
      feature,
      useTrafficSignIcons,
      iconUrl,
      iconScale,
      iconType,
      this.showDirection,
      this.showRealExistence,
    );
  }

  private async createBasemapLayerGroup(basemapConfig: LayerConfig) {
    const { layers, sourceUrl } = basemapConfig;

    console.log("Using optionsFromCapabilities for proper WMTS configuration");

    const basemapLayers = await Promise.all(
      layers.map(async ({ identifier }, index) => {
        if (sourceUrl) {
          try {
            // Fetch WMTS capabilities and let OpenLayers parse it correctly
            const capabilitiesUrl = `${sourceUrl}?SERVICE=WMTS&REQUEST=GetCapabilities`;

            const response = await fetch(capabilitiesUrl);
            if (!response.ok) {
              throw new Error(`Failed to fetch capabilities: ${response.status} ${response.statusText}`);
            }

            const capabilitiesText = await response.text();
            const parser = new WMTSCapabilities();
            const capabilities = parser.read(capabilitiesText);

            // Check if our desired layer exists
            const layerExists = capabilities.Contents?.Layer?.find((l: WMTSLayer) => l.Identifier === identifier);
            if (!layerExists) {
              console.error(
                `Layer ${identifier} not found in capabilities. Available layers:`,
                capabilities.Contents?.Layer?.map((l: WMTSLayer) => l.Identifier) || [],
              );
              throw new Error(`Layer ${identifier} not found in WMTS capabilities`);
            }

            // Use optionsFromCapabilities to get the correct configuration
            const options = optionsFromCapabilities(capabilities, {
              layer: identifier,
              matrixSet: "ETRS-GK25",
              // Don't specify style, let it use the default
            });

            if (!options) {
              console.error("optionsFromCapabilities returned null. Available layer info:", layerExists);
              throw new Error(`Could not create WMTS options for layer ${identifier} with ETRS-GK25 matrix set`);
            }

            if (!options.url) {
              options.url = sourceUrl;
            }

            // Remove the restrictive extent from tile grid
            // The parsed extent is too small and excludes your working tiles
            // This is kind of a hack to fix it
            // might be something related with resolutions and extent mismatch in capabilities
            // LIIK-857 created to investigate further
            if (options.tileGrid) {
              // Fix the origin using working tile coordinates
              // Working tile: TileCol=510, TileRow=835 at level 10 (resolution index 10 = 256)
              // We know this tile should be at world coordinates around Helsinki city center
              const resolutions = options.tileGrid.getResolutions();
              const level10Resolution = resolutions[10]; // Should be 256
              const tileSize = options.tileGrid.getTileSize(0) || 256;
              const worldTileSize = level10Resolution * (typeof tileSize === "number" ? tileSize : 256);

              console.log("Level 10 resolution:", level10Resolution);
              console.log("Tile size:", tileSize);
              console.log("World tile size:", worldTileSize);

              // Calculate origin from working tile coordinates
              // If tile [510, 835] should be at Helsinki center coordinates [25499052, 6675851]
              const [helsinkiCenterX, helsinkiCenterY] = this.getDefaulViewCenter();

              // Apply manually measured offset correction
              // Measured offset: WMS [25497614,6675744] vs WMTS [25500763,6673067]
              // Difference: X: +3149m (too far east), Y: -2677m (too far south)
              // Correction: subtract from X, add to Y
              const offsetCorrectionX = -3149;
              const offsetCorrectionY = +2677;

              // Calculate origin that would make tile [510, 835] contain Helsinki center
              const originX = helsinkiCenterX - 510 * worldTileSize + offsetCorrectionX;
              const originY = helsinkiCenterY + 835 * worldTileSize + offsetCorrectionY;

              console.log("Calculated origin with offset correction:", [originX, originY]);
              console.log("Applied correction: X", offsetCorrectionX, "Y", offsetCorrectionY);

              // Create new tile grid with corrected origin
              const newTileGrid = new WMTSTileGrid({
                origin: [originX, originY],
                resolutions: options.tileGrid.getResolutions(),
                matrixIds: options.tileGrid.getMatrixIds(),
                tileSize: options.tileGrid.getTileSize(0),
                // No extent property = full coverage
              });

              options.tileGrid = newTileGrid;
            }

            // Create WMTS source with parsed options
            const wmtsSource = new WMTS({
              ...options,
              projection: this.getProjection(),
              crossOrigin: "anonymous",
            });

            const layer = new TileLayer({
              source: wmtsSource,
              visible: index === 0,
            });

            if (index === 0) {
              this.visibleBasemap = identifier;
            }
            this.basemapLayers[identifier] = layer;
            return layer;
          } catch (error) {
            console.error(`WMTS setup failed for ${identifier}:`, error);
            throw error; // Don't fallback, let's see the error
          }
        }

        // If no wmtsUrl, throw error
        throw new Error("WMTS URL required but not provided");
      }),
    );

    return new LayerGroup({
      layers: basemapLayers,
    });
  }

  private createPlanRealDiffVectorLayerGroup(mapConfig: MapConfig) {
    const { overlayConfig } = mapConfig;
    const { layers } = overlayConfig;
    this.planRealDiffVectorLayers = Object.fromEntries(
      layers
        .filter((layer) => layer.identifier.includes("real"))
        .map((layer) => {
          return [getDiffLayerIdentifier(layer), Map.createPlanRealDiffVectorLayer()];
        }),
    );
    return new LayerGroup({ layers: Object.values(this.planRealDiffVectorLayers) });
  }

  private createNonClusteredOverlayLayerGroup(mapConfig: MapConfig) {
    const { overlayConfig } = mapConfig;
    const { layers } = overlayConfig;
    const overlayLayers = layers
      .filter(({ clustered }) => !clustered)
      .map(({ identifier, use_traffic_sign_icons }) => {
        const vectorLayer = new VectorLayer({
          style: (feature: FeatureLike) => {
            if (!this.isFeatureVisible(feature)) return undefined;
            return this.getOverlayFeatureStyle(feature, use_traffic_sign_icons);
          },
          visible: false,
          opacity: identifier.includes("plan") ? 0.5 : 1,
        });

        this.nonClusteredOverlayLayers[identifier] = vectorLayer;
        return vectorLayer;
      });

    return new LayerGroup({
      layers: overlayLayers,
    });
  }

  private createClusteredOverlayLayerGroup(mapConfig: MapConfig) {
    const { overlayConfig } = mapConfig;
    const { layers } = overlayConfig;
    // Fetch device layers
    const overlayLayers = layers
      .filter(({ clustered }) => clustered)
      .map(({ identifier, use_traffic_sign_icons }) => {
        const styleCache: { [key: string]: Style | Style[] | undefined } = {};
        const isPlanLayer = identifier.includes("plan");

        const getStyleCacheKey = (
          visibleFeatures: FeatureLike[],
          size: number,
          hasPlanWithoutReal: boolean,
        ): string | undefined => {
          const iconUrl = this.getCurrentIconUrl();
          const iconScale = this.getCurrentIconScale();
          const iconType = this.getCurrentIconType();
          const settingsKey = `${iconUrl}::${iconScale}::${iconType}::${this.showDirection}`;

          if (size > 1) {
            return `${size}::${hasPlanWithoutReal}::${settingsKey}`;
          }

          if (size === 1) {
            const feature = visibleFeatures[0];
            const deviceCode = feature.get("device_type_code");
            const direction = feature.getProperties()["direction"];
            if (deviceCode) {
              return `${deviceCode}::${direction ?? "none"}::${hasPlanWithoutReal}::${settingsKey}`;
            }
          }
          return undefined;
        };

        const getClusterStyle = (size: number, hasPlanWithoutReal: boolean): Style[] => {
          const color = isPlanLayer
            ? hasPlanWithoutReal
              ? ClusterColor.PlanWithoutReal
              : ClusterColor.Plan
            : ClusterColor.Real;
          return [
            new Style({
              image: new Circle({
                radius: 14,
                stroke: new Stroke({ color: "#fff" }),
                fill: new Fill({ color }),
              }),
              text: new Text({
                text: `${size}`,
                font: "bold 14px sans-serif",
                fill: new Fill({ color: "#000" }),
              }),
            }),
          ];
        };

        const getImageStyle = (clusterFeature: FeatureLike) => {
          if (typeof clusterFeature.get !== "function") return undefined;

          const features = clusterFeature.get("features");
          if (!features || features.length === 0) {
            return undefined;
          }
          // Filter out features that are below the distance threshold
          const visibleFeatures = features.filter((f: FeatureLike) => this.isFeatureVisible(f));
          const size: number = visibleFeatures.length;

          if (size === 0) return undefined; // Hide cluster entirely if all its contents are hidden

          // False also when the markers of plans without a real are turned off
          const hasPlanWithoutReal =
            isPlanLayer &&
            this.showRealExistence &&
            visibleFeatures.some((f: FeatureLike) => f.get("real_count") === 0);
          const cacheKey = getStyleCacheKey(visibleFeatures, size, hasPlanWithoutReal);

          let styleResult = cacheKey ? styleCache[cacheKey] : undefined;
          if (styleResult) {
            return styleResult;
          }

          if (size > 1) {
            styleResult = getClusterStyle(size, hasPlanWithoutReal);
          } else {
            styleResult = this.getOverlayFeatureStyle(visibleFeatures[0], use_traffic_sign_icons);
          }

          if (cacheKey && styleResult) {
            styleCache[cacheKey] = styleResult;
          }
          return styleResult;
        };

        const vectorLayer = new VectorLayer({
          style: (clusterFeature: FeatureLike) => {
            return getImageStyle(clusterFeature);
          },
          visible: false,
        });

        this.clusteredOverlayLayers[identifier] = vectorLayer;
        return vectorLayer;
      });
    return new LayerGroup({
      layers: overlayLayers,
    });
  }

  private createNonClusteredSource(wfsUrl: string) {
    return this.createVectorSource(wfsUrl);
  }

  private createClusterSource(wfsUrl: string) {
    const vectorSource = this.createVectorSource(wfsUrl);

    return new Cluster({
      distance: 40, // Distance in pixels within which features will be clustered together.
      source: vectorSource,
      geometryFunction: this.clusterGeometryFunction,
      createCluster: this.createCluster,
    });
  }

  private createVectorSource(wfsUrl: string) {
    const vectorSource = new VectorSource({
      format: this.geojsonFormat,
      url: wfsUrl,
    });
    return vectorSource;
  }

  private clusterGeometryFunction = (feature: FeatureLike) => {
    // Skip features hidden by the real/plan distance threshold setting
    if (!this.isFeatureVisible(feature)) {
      return null;
    }
    const geometry = feature.getGeometry();
    if (geometry instanceof Point) {
      return geometry;
    } else {
      const extent = feature.getGeometry()?.getExtent();
      if (!extent) {
        return null;
      }
      return new Point(getCenter(extent));
    }
  };

  private createCluster(point: Point, features: Array<OlFeature>) {
    return new OlFeature({
      geometry: features[0].getGeometry(),
      features: features,
    });
  }

  private getProjection(): Projection {
    return new Projection({
      code: this.projectionCode,
      extent: [25440000, 6630000, 25571072, 6761072],
      units: "m",
      axisOrientation: "neu",
    });
  }

  private getControls(): Collection<Control> {
    const mousePosition = new MousePosition({
      coordinateFormat: createStringXY(0),
      projection: this.projectionCode,
      className: "mouse-position",
    });

    const scaleLine = new ScaleLine();

    return defaultControls().extend([mousePosition, scaleLine]);
  }

  private getDefaulViewCenter() {
    return [25499052.02, 6675851.38];
  }

  private getCurrentBoundingBox() {
    return this.map.getView().calculateExtent();
  }
}

export default new Map();
