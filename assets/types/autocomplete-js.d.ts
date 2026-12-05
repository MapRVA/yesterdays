// @tarekraafat/autocomplete.js ships without types. Only the options and
// members assets/js/components/multi_select_autocomplete.ts uses are declared.
declare module "@tarekraafat/autocomplete.js" {
  export interface AutoCompleteResult<T> {
    match: string;
    value: T;
    key?: string;
  }

  export interface AutoCompleteSelectionEvent<T> extends CustomEvent {
    detail: { selection: AutoCompleteResult<T> };
  }

  export interface AutoCompleteConfig<T> {
    selector: string | (() => HTMLInputElement);
    placeHolder?: string;
    threshold?: number;
    debounce?: number;
    data: {
      src: (query: string) => Promise<T[] | Error> | T[];
      keys?: string[];
      cache?: boolean;
    };
    resultsList?: {
      maxResults?: number;
    };
    resultItem?: {
      element?: (item: HTMLElement, data: AutoCompleteResult<T>) => void;
    };
    searchEngine?: (query: string, record: string) => string | undefined;
    events?: {
      input?: {
        selection?: (event: AutoCompleteSelectionEvent<T>) => void;
        focus?: (event: FocusEvent) => void;
      };
    };
  }

  export default class AutoComplete<T = unknown> {
    constructor(config: AutoCompleteConfig<T>);
    input: HTMLInputElement;
    start(query?: string): void;
    close(): void;
  }
}
