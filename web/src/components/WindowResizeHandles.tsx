import React from 'react';
import type { WindowResizeDirection } from '../types';

const RESIZE_DIRECTIONS: readonly WindowResizeDirection[] = [
  'n',
  's',
  'e',
  'w',
  'ne',
  'nw',
  'se',
  'sw',
];

export interface WindowResizeHandlesProps {
  enabled: boolean;
  onStartResize: (direction: WindowResizeDirection) => void;
}

/**
 * Invisible desktop-only edge and corner handles enabling smooth resizing on
 * frameless WinForms/WebView2 windows without triggering native white borders.
 */
export const WindowResizeHandles: React.FC<WindowResizeHandlesProps> = ({
  enabled,
  onStartResize,
}) => {
  if (!enabled) return null;
  return (
    <>
      {RESIZE_DIRECTIONS.map((dir) => (
        <div
          key={dir}
          className={`window-resize-handle window-resize-handle--${dir}`}
          data-no-drag="true"
          data-testid={`window-resize-${dir}`}
          aria-hidden="true"
          onMouseDown={(event) => {
            if (event.button !== 0) return;
            event.preventDefault();
            event.stopPropagation();
            onStartResize(dir);
          }}
        />
      ))}
    </>
  );
};
