// @openhistoricalmap/maplibre-gl-dates ships CommonJS without types. Only the
// helpers assets/js/components/map_date uses are declared here.
declare module "@openhistoricalmap/maplibre-gl-dates" {
  import type { FilterSpecification } from "maplibre-gl";

  export interface DateRange {
    startDate: Date | false;
    startDecimalYear: number | false;
    startISODate: string | false;
    endDate: Date | false;
    endDecimalYear: number | false;
    endISODate: string | false;
  }

  interface MapLibreGlDates {
    /** The range a YYYY, YYYY-MM or YYYY-MM-DD date (or a Date) covers. */
    dateRangeFromDate(date: string | Date): DateRange | undefined;
    /**
     * The given filter, also requiring the feature to overlap the date range
     * held in the map's global state.
     */
    constrainLayerToDateRange(
      filter: FilterSpecification | null | undefined | void,
    ): FilterSpecification;
  }

  const dates: MapLibreGlDates;
  export default dates;
}
