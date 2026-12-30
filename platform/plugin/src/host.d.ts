// Compile-time description of Lantern's own narrow host boundary. This file
// provides no runtime code. The desktop loads the module named "siyuan".
declare module "siyuan" {
  type HostEvent =
    | "click-editortitleicon"
    | "open-menu-doctree"
    | "ws-main"
    | "sync-start"
    | "sync-end"
    | "sync-fail"
    | "closed-notebook"
    | "lock-screen";
  interface HostEvents {
    on(name: HostEvent, listener: (event: CustomEvent) => void): void;
    off(name: HostEvent, listener: (event: CustomEvent) => void): void;
  }
  export class Plugin {
    app: unknown;
    eventBus: HostEvents;
    addCommand(value: { langKey: string; execute: () => void }): void;
    addTopBar(value: {
      id: string;
      title: string;
      icon: string;
      callback: () => void;
    }): unknown;
    removeTopBar(id: string): void;
    loadData(key: string): Promise<{ base?: unknown } | null>;
    saveData(
      key: string,
      value: { base: string; version: number },
    ): Promise<unknown>;
  }
  export class Dialog {
    constructor(options: {
      title: string;
      content: string;
      width: string;
      height: string;
      destroyCallback: () => void;
    });
    element: HTMLElement;
    destroy(): void;
  }
  export function openTab(options: {
    app: unknown;
    doc: { id: string };
    removeCurrentTab: boolean;
  }): Promise<unknown>;
  export function getActiveEditor():
    { protyle: { block: { rootID: string } } } | undefined;
}
