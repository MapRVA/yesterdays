// Entry point for the staff batch review of staged (PreCollection) images.
import "../../styles/pages/precollection-review.css";

type Decision = "keep" | "discard";

interface ReviewImage {
  id: number;
  title: string;
  thumbnail: string;
  permalink: string;
  date: string;
  creator: string;
  ref: string;
  originalUrl: string;
  description: string;
}

interface ReviewConfig {
  batchUuid: string;
  readOnly: boolean;
  expiresAt: string;
  submitUrl: string;
  listUrl: string;
  images: ReviewImage[];
}

interface SubmitResponse {
  success: boolean;
  error?: string;
  redirect?: string;
}

interface PrecollectionReview {
  images: ReviewImage[];
  decisions: Record<number, Decision>;
  focus: number;
  lightboxOpen: boolean;
  submitting: boolean;
  error: string;
  now: number;
  readonly current: ReviewImage | null;
  readonly keepCount: number;
  readonly discardCount: number;
  readonly undecidedCount: number;
  readonly allDecided: boolean;
  readonly timeLeftLabel: string;
  init(): void;
  destroy(): void;
  decide(id: number, decision: Decision): void;
  markRemaining(decision: Decision): void;
  clearAll(): void;
  move(delta: number): void;
  focusFirstUndecided(): void;
  openLightbox(index: number): void;
  closeLightbox(): void;
  submit(): Promise<void>;
  handleKey(event: KeyboardEvent): void;
}

const config = JSON.parse(
  document.getElementById("precollection-review-config")?.textContent ?? "{}",
) as ReviewConfig;

const storageKey = `precollection-review:${config.batchUuid}`;
const expiresAt = Date.parse(config.expiresAt);

function loadDecisions(): Record<number, Decision> {
  const ids = new Set(config.images.map((image) => image.id));
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey) ?? "{}") as Record<
      string,
      unknown
    >;
    const decisions: Record<number, Decision> = {};
    for (const [key, value] of Object.entries(saved)) {
      const id = Number(key);
      if (ids.has(id) && (value === "keep" || value === "discard")) {
        decisions[id] = value;
      }
    }
    return decisions;
  } catch {
    return {};
  }
}

function isTyping(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement &&
    (target.isContentEditable ||
      ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName))
  );
}

// Cards per grid row, read from the layout so Up/Down follow the columns.
function columnCount(): number {
  const grid = document.getElementById("precollection-review-grid");
  const cells = grid
    ? Array.from(grid.children).filter((cell) => cell.tagName !== "TEMPLATE")
    : [];
  const first = cells[0];
  if (!(first instanceof HTMLElement)) return 1;
  const top = first.offsetTop;
  const sameRow = cells.filter(
    (cell) => cell instanceof HTMLElement && cell.offsetTop === top,
  ).length;
  return Math.max(1, sameRow);
}

function formatTimeLeft(ms: number): string {
  if (ms <= 0) return "reservation expired";
  const minutes = Math.floor(ms / 60000);
  const hours = Math.floor(minutes / 60);
  if (hours > 0) return `${hours}h ${minutes % 60}m left`;
  return `${minutes}m left`;
}

window.Alpine.data("precollectionReview", function (): PrecollectionReview {
  let clock: number | undefined;
  let submitted = false;
  let onKeydown: ((event: KeyboardEvent) => void) | undefined;
  let onBeforeUnload: ((event: BeforeUnloadEvent) => void) | undefined;

  return {
    images: config.images,
    decisions: loadDecisions(),
    focus: 0,
    lightboxOpen: false,
    submitting: false,
    error: "",
    now: Date.now(),

    get current() {
      return this.images[this.focus] ?? null;
    },

    get keepCount() {
      return Object.values(this.decisions).filter((d) => d === "keep").length;
    },

    get discardCount() {
      return Object.values(this.decisions).filter((d) => d === "discard").length;
    },

    get undecidedCount() {
      return this.images.length - Object.keys(this.decisions).length;
    },

    get allDecided() {
      return this.undecidedCount === 0;
    },

    get timeLeftLabel() {
      return formatTimeLeft(expiresAt - this.now);
    },

    init() {
      // Listeners close over `this` here, Alpine's reactive proxy, so their
      // changes re-render the page.
      onKeydown = (event) => this.handleKey(event);
      onBeforeUnload = (event) => {
        if (!submitted && !config.readOnly && Object.keys(this.decisions).length) {
          event.preventDefault();
        }
      };
      clock = window.setInterval(() => {
        this.now = Date.now();
      }, 30000);
      window.addEventListener("keydown", onKeydown);
      window.addEventListener("beforeunload", onBeforeUnload);
    },

    destroy() {
      window.clearInterval(clock);
      if (onKeydown) window.removeEventListener("keydown", onKeydown);
      if (onBeforeUnload) {
        window.removeEventListener("beforeunload", onBeforeUnload);
      }
    },

    decide(id, decision) {
      if (config.readOnly) return;
      // Choosing the current decision again clears it.
      if (this.decisions[id] === decision) {
        delete this.decisions[id];
      } else {
        this.decisions[id] = decision;
      }
      persist(this.decisions);
    },

    markRemaining(decision) {
      for (const image of this.images) {
        if (!(image.id in this.decisions)) this.decisions[image.id] = decision;
      }
      persist(this.decisions);
    },

    clearAll() {
      if (!window.confirm("Clear every decision in this batch?")) return;
      this.decisions = {};
      persist(this.decisions);
    },

    move(delta) {
      const next = Math.min(Math.max(this.focus + delta, 0), this.images.length - 1);
      this.focus = next;
      const image = this.images[next];
      if (image && !this.lightboxOpen) {
        document
          .getElementById(`pi-card-${image.id}`)
          ?.scrollIntoView({ block: "nearest" });
      }
    },

    focusFirstUndecided() {
      const index = this.images.findIndex((image) => !(image.id in this.decisions));
      const image = this.images[index];
      if (!image) return;
      this.focus = index;
      // Centered so the sticky toolbar can't cover the card.
      document
        .getElementById(`pi-card-${image.id}`)
        ?.scrollIntoView({ block: "center" });
    },

    openLightbox(index) {
      this.focus = index;
      this.lightboxOpen = true;
    },

    closeLightbox() {
      this.lightboxOpen = false;
    },

    async submit() {
      if (config.readOnly || !this.allDecided || this.submitting) return;
      const message =
        `Submit ${this.keepCount} keep and ${this.discardCount} discard? ` +
        "Discarded images are deleted.";
      if (!window.confirm(message)) return;

      this.submitting = true;
      this.error = "";
      try {
        const response = await fetch(config.submitUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-CSRFToken": window.getCsrfToken(),
          },
          body: JSON.stringify({ decisions: this.decisions }),
        });
        const data = (await response.json()) as SubmitResponse;
        if (!response.ok || !data.success) {
          throw new Error(data.error ?? `Submit failed (${response.status})`);
        }
        submitted = true;
        localStorage.removeItem(storageKey);
        window.location.href = data.redirect ?? config.listUrl;
      } catch (err) {
        this.error = err instanceof Error ? err.message : String(err);
        this.submitting = false;
      }
    },

    handleKey(event) {
      if (isTyping(event.target) || event.metaKey || event.ctrlKey || event.altKey) {
        return;
      }
      const image = this.current;
      switch (event.key) {
        case "ArrowLeft":
          this.move(-1);
          break;
        case "ArrowRight":
          this.move(1);
          break;
        case "ArrowUp":
          if (this.lightboxOpen) return;
          this.move(-columnCount());
          break;
        case "ArrowDown":
          if (this.lightboxOpen) return;
          this.move(columnCount());
          break;
        case "k":
        case "K":
        case "1":
          if (!image) return;
          this.decide(image.id, "keep");
          if (this.decisions[image.id]) this.move(1);
          break;
        case "d":
        case "D":
        case "2":
          if (!image) return;
          this.decide(image.id, "discard");
          if (this.decisions[image.id]) this.move(1);
          break;
        case "u":
        case "U":
        case "3":
          if (!image || config.readOnly) return;
          delete this.decisions[image.id];
          persist(this.decisions);
          break;
        case "Enter":
          if (this.lightboxOpen) this.closeLightbox();
          else this.openLightbox(this.focus);
          break;
        case "Escape":
          if (!this.lightboxOpen) return;
          this.closeLightbox();
          break;
        default:
          return;
      }
      event.preventDefault();
    },
  };
});

function persist(decisions: Record<number, Decision>): void {
  try {
    localStorage.setItem(storageKey, JSON.stringify(decisions));
  } catch {
    // Storage full or disabled: decisions still live in the page.
  }
}
