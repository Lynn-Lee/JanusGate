declare module 'guacamole-common-js' {
  namespace Guacamole {
    class Display {
      getElement(): HTMLElement;
      scale(scale: number): void;
    }
    class SessionRecording {
      onload: (() => void) | null;
      onplay: (() => void) | null;
      onpause: (() => void) | null;
      onseek: ((position: number, current?: number, total?: number) => void) | null;
      constructor(source: Blob);
      getDisplay(): Display;
      getDuration(): number;
      getPosition(): number;
      isPlaying(): boolean;
      play(): void;
      pause(): void;
      seek(position: number, callback?: () => void): void;
      cancel(): void;
    }
  }
  const Guacamole: {
    SessionRecording: typeof Guacamole.SessionRecording;
  };
  export default Guacamole;
}
