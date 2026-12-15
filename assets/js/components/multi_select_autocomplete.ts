import autoComplete from "@tarekraafat/autocomplete.js";
import "../../styles/components/autocomplete.css";

/**
 * A type-to-search picker that builds up a list of selected items, each shown
 * as a removable pill. Backs the subject and collection filters on the search
 * page and the subject filter in the image grid's filter cards.
 *
 * The server does the (fuzzy) filtering and ranking: results are never
 * dropped or reordered client-side. Literal substring hits are wrapped in
 * <mark>; typo-only hits render as plain text.
 */

export interface PickerItem {
  id: number | string;
}

export interface MultiSelectAutocompleteOptions<T extends PickerItem> {
  input: HTMLInputElement;
  pillContainer: HTMLElement;
  /** Suggestions for the query, best first. */
  fetchSuggestions: (query: string) => Promise<T[]>;
  /** The item property the dropdown matches and highlights against. */
  key: keyof T & string;
  /** Text for an item's pill. */
  label: (item: T) => string;
  /**
   * HTML for a dropdown row, given the item and its already-escaped,
   * highlighted ``key`` text. Defaults to just that text.
   */
  renderItem?: (item: T, matchHtml: string) => string;
  /** Characters required before suggesting; 0 suggests on focus. */
  threshold?: number;
  maxResults?: number;
  placeholder?: string;
  /** Classes for each pill badge. */
  pillClass?: string;
  onChange?: (selected: T[]) => void;
}

export interface MultiSelectAutocomplete<T extends PickerItem> {
  getSelected(): T[];
  setSelected(items: T[]): void;
  getIds(): string[];
  clear(): void;
}

export function escapeHtml(text: string): string {
  const div = document.createElement("div");
  div.textContent = text;
  return div.innerHTML;
}

/** Escape ``record`` and <mark> the first literal occurrence of ``query``.
 * Fits autoComplete.js's ``searchEngine(query, record)`` signature. */
export function highlight(query: string, record: string): string {
  const idx = query ? record.toLowerCase().indexOf(query.toLowerCase()) : -1;
  if (idx === -1) return escapeHtml(record);
  return (
    escapeHtml(record.slice(0, idx)) +
    "<mark>" +
    escapeHtml(record.slice(idx, idx + query.length)) +
    "</mark>" +
    escapeHtml(record.slice(idx + query.length))
  );
}

export function createMultiSelectAutocomplete<T extends PickerItem>(
  options: MultiSelectAutocompleteOptions<T>,
): MultiSelectAutocomplete<T> {
  const {
    input,
    pillContainer,
    fetchSuggestions,
    key,
    label,
    renderItem = (_item, matchHtml) => matchHtml,
    threshold = 2,
    maxResults = 15,
    placeholder,
    pillClass = "badge bg-primary d-flex align-items-center",
    onChange,
  } = options;

  let selected: T[] = [];

  function render(): void {
    pillContainer.innerHTML = selected
      .map(
        (item) => `
          <span class="${pillClass}">
            ${escapeHtml(label(item))}
            <button type="button" class="btn-close btn-close-white ms-2"
                    aria-label="Remove ${escapeHtml(label(item))}"
                    data-id="${escapeHtml(String(item.id))}"></button>
          </span>`,
      )
      .join("");
  }

  function update(items: T[]): void {
    selected = items;
    render();
    onChange?.(selected);
  }

  pillContainer.addEventListener("click", (event) => {
    const button = (event.target as Element).closest<HTMLElement>(
      "button.btn-close",
    );
    if (!button) return;
    const id = button.dataset.id;
    update(selected.filter((item) => String(item.id) !== id));
  });

  const picker = new autoComplete<T>({
    selector: () => input,
    placeHolder: placeholder ?? input.placeholder,
    threshold,
    data: {
      src: async (query) => {
        try {
          return await fetchSuggestions(query);
        } catch (error) {
          return error instanceof Error ? error : new Error(String(error));
        }
      },
      keys: [key],
      cache: false,
    },
    resultsList: { maxResults },
    resultItem: {
      element: (item, data) => {
        item.style.cssText =
          "display: flex; justify-content: space-between; align-items: center;";
        item.innerHTML = renderItem(data.value, data.match);
      },
    },
    // Never drop a result: the server already decided what matches.
    searchEngine: (query, record) => highlight(query, String(record ?? "")),
    events: {
      input: {
        selection: (event) => {
          const choice = event.detail.selection.value;
          if (!selected.some((item) => String(item.id) === String(choice.id))) {
            update([...selected, choice]);
          }
          picker.input.value = "";
        },
        // With no threshold, offer suggestions as soon as the box is entered.
        ...(threshold === 0 && { focus: () => picker.start() }),
      },
    },
  });

  return {
    getSelected: () => [...selected],
    setSelected: (items) => update([...items]),
    getIds: () => selected.map((item) => String(item.id)),
    clear: () => update([]),
  };
}

export interface SubjectSuggestion extends PickerItem {
  title: string;
  description?: string | null;
  wikidata_id?: string | null;
  matched_alias?: string | null;
}

/**
 * The subject picker: suggestions from the subject autocomplete endpoint,
 * each shown with its description and Wikidata ID, plus the alias that
 * matched when the query hit one rather than the title.
 */
export function createSubjectAutocomplete(
  options: Pick<
    MultiSelectAutocompleteOptions<SubjectSuggestion>,
    "input" | "pillContainer" | "pillClass" | "onChange"
  > & { url?: string },
): MultiSelectAutocomplete<SubjectSuggestion> {
  const url = options.url ?? "/api/v1/subjects/autocomplete/";
  return createMultiSelectAutocomplete<SubjectSuggestion>({
    ...options,
    key: "title",
    label: (subject) => subject.title,
    placeholder: "Search for a subject by name...",
    fetchSuggestions: async (query) => {
      const response = await fetch(`${url}?q=${encodeURIComponent(query)}`);
      if (!response.ok) {
        throw new Error(`Subject autocomplete failed: ${response.status}`);
      }
      return (await response.json()) as SubjectSuggestion[];
    },
    renderItem: (subject, matchHtml) => {
      const description = subject.description
        ? escapeHtml(subject.description.substring(0, 40)) + "..."
        : "";
      const alias = subject.matched_alias
        ? ` <small class="text-muted">aka ${escapeHtml(subject.matched_alias)}</small>`
        : "";
      return `
        <span style="text-overflow: ellipsis; white-space: nowrap; overflow: hidden;">
          ${matchHtml}${alias} <small class="text-muted ms-2">${description}</small>
        </span>
        <span class="text-muted" style="display: flex; align-items: center; font-size: 13px; font-weight: 100; text-transform: uppercase;">
          ${escapeHtml(subject.wikidata_id ?? "")}
        </span>`;
    },
  });
}
