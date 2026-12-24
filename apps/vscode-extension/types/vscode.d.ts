interface Thenable<T> extends Promise<T> {}

declare module "vscode" {
  export interface Disposable { dispose(): void }
  export interface SecretStorage {
    get(key: string): Thenable<string | undefined>;
    store(key: string, value: string): Thenable<void>;
    delete(key: string): Thenable<void>;
  }
  export interface Memento {
    get<T>(key: string, defaultValue: T): T;
    update(key: string, value: unknown): Thenable<void>;
  }
  export interface ExtensionContext { subscriptions: Disposable[]; secrets: SecretStorage; globalState: Memento }
  export interface QuickPickItem { label: string; description?: string; detail?: string }
  export interface Configuration { get<T>(key: string, defaultValue: T): T; update(key: string, value: unknown, target?: unknown): Thenable<void> }
  export interface StatusBarItem extends Disposable { text: string; command?: string; show(): void }
  export const ConfigurationTarget: { Global: unknown };
  export const window: {
    showInputBox(options?: { prompt?: string; password?: boolean; value?: string }): Thenable<string | undefined>;
    showQuickPick<T extends QuickPickItem>(items: readonly T[], options?: { placeHolder?: string }): Thenable<T | undefined>;
    showInformationMessage(message: string, ...items: unknown[]): Thenable<unknown>;
    showErrorMessage(message: string): Thenable<unknown>;
    showWarningMessage(message: string): Thenable<unknown>;
    createStatusBarItem(): StatusBarItem;
  };
  export const workspace: { getConfiguration(section?: string): Configuration; workspaceFolders?: Array<{ uri: { fsPath: string } }> };
  export const commands: { registerCommand(id: string, callback: (...args: any[]) => unknown): Disposable };
  export const StatusBarAlignment: { Left: number };
}
