import '@testing-library/jest-dom/vitest';
import {configure} from '@testing-library/dom';

configure({asyncUtilTimeout:5000});
globalThis.ResizeObserver = class {observe() {} unobserve() {} disconnect() {}};
HTMLElement.prototype.scrollIntoView = () => {};
HTMLElement.prototype.hasPointerCapture = () => false;
HTMLElement.prototype.releasePointerCapture = () => {};
HTMLDialogElement.prototype.showModal = function () {this.open = true;};
HTMLDialogElement.prototype.close = function () {
  this.open = false;
  this.dispatchEvent(new Event('close'));
};
