const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { runInNewContext } = require('node:vm');

const script = readFileSync('static/js/nexus-image-cropper.js', 'utf8');

/* Same minimal-DOM approach as the other component tests, with the three extra
   pieces a cropper needs: an HTML parser for the dialog shell it builds, a
   canvas that records what it was asked to draw and hands back a blob, and a
   File/DataTransfer pair so the "write the crop back into the input" step can
   be checked end to end. */

const VOID_TAGS = new Set(['img', 'input', 'br', 'hr', 'link', 'meta', 'source']);

function matchesSimple(el, selector) {
    const tokens = /(^[a-zA-Z][\w-]*)|(:not\([^)]*\))|(#[\w-]+)|(\.[\w-]+)|(\[[^\]]*\])/g;
    let match;
    while ((match = tokens.exec(selector))) {
        const token = match[0];
        if (/^[a-zA-Z]/.test(token)) {
            if (el.tagName !== token.toLowerCase()) return false;
        } else if (token.startsWith(':not(')) {
            if (matchesSimple(el, token.slice(5, -1))) return false;
        } else if (token[0] === '#') {
            if (el.getAttribute('id') !== token.slice(1)) return false;
        } else if (token[0] === '.') {
            if (!el.classList.contains(token.slice(1))) return false;
        } else {
            const body = token.slice(1, -1);
            const eq = body.indexOf('=');
            if (eq === -1) {
                if (!el.hasAttribute(body)) return false;
            } else {
                const value = body.slice(eq + 1).replace(/^["']|["']$/g, '');
                if (el.getAttribute(body.slice(0, eq)) !== value) return false;
            }
        }
    }
    return true;
}

/* A descendant combinator: the last simple selector applies to the element and
   each earlier one to some ancestor of it. */
function matchesCompound(el, parts) {
    if (!matchesSimple(el, parts[parts.length - 1])) return false;
    let node = el.parentNode;
    for (let index = parts.length - 2; index >= 0; index -= 1) {
        while (node && !matchesSimple(node, parts[index])) node = node.parentNode;
        if (!node) return false;
        node = node.parentNode;
    }
    return true;
}

class ClassList {
    constructor(element) { this.element = element; this.names = new Set(); }
    add(name) { this.names.add(name); }
    remove(name) { this.names.delete(name); }
    contains(name) { return this.names.has(name); }
}

class Element {
    constructor(tagName) {
        this.tagName = String(tagName).toLowerCase();
        this.attributes = {};
        this.children = [];
        this.listeners = {};
        this.parentNode = null;
        this.dataset = {};
        this.style = {};
        this.classList = new ClassList(this);
        this.textContent = '';
        this.hidden = false;
        this.value = '';
        this.disabled = false;
        this._width = 320;
        if (this.tagName === 'canvas') this.installCanvas();
    }

    /* Layout, as a browser reports it: an element inside a `display: none`
       ancestor measures zero. The cropper used to read the stage before the
       dialog was shown, so it always fell back to a fixed width — which is the
       bug these tests have to be able to see. */
    get clientWidth() {
        let node = this;
        while (node) {
            if (node.hidden) return 0;
            node = node.parentNode;
        }
        return this._width;
    }
    set clientWidth(value) { this._width = value; }

    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null;
    }
    hasAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name); }

    get className() { return Array.from(this.classList.names).join(' '); }
    set className(value) {
        this.classList.names = new Set(String(value).split(/\s+/).filter(Boolean));
    }

    appendChild(child) { child.parentNode = this; this.children.push(child); return child; }

    addEventListener(type, handler, options) {
        (this.listeners[type] = this.listeners[type] || []).push({ handler, options });
    }

    dispatch(type, event = {}) {
        const payload = Object.assign({
            key: '', preventDefault() {}, clientX: 0, clientY: 0, deltaY: 0,
        }, event);
        (this.listeners[type] || []).forEach(entry => entry.handler(payload));
        return payload;
    }

    focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }
    getBoundingClientRect() {
        return { left: 0, top: 0, width: this.clientWidth, height: this.clientHeight || this.clientWidth };
    }

    descendants() {
        return this.children.reduce((all, child) => all.concat([child], child.descendants()), []);
    }

    querySelectorAll(selector) {
        const alternatives = selector.split(',')
            .map(part => part.trim().split(/\s+/).filter(Boolean))
            .filter(parts => parts.length);
        return this.descendants().filter(
            el => alternatives.some(parts => matchesCompound(el, parts))
        );
    }

    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }

    closest(selector) {
        let node = this;
        while (node) {
            if (matchesSimple(node, selector)) return node;
            node = node.parentNode;
        }
        return null;
    }

    set innerHTML(html) {
        this.children = [];
        const stack = [this];
        const tagToken = /<(\/)?([a-zA-Z][\w-]*)((?:[^>]*?))(\/)?>/g;
        const attrToken = /([\w-]+)(?:="([^"]*)")?/g;
        let match;
        while ((match = tagToken.exec(html))) {
            const [, closing, tag, attributeText, selfClosing] = match;
            if (closing) { stack.pop(); continue; }
            const element = new Element(tag);
            element.ownerDocument = this.ownerDocument;
            let attribute;
            attrToken.lastIndex = 0;
            while ((attribute = attrToken.exec(attributeText))) {
                element.setAttribute(attribute[1], attribute[2] === undefined ? '' : attribute[2]);
            }
            stack[stack.length - 1].appendChild(element);
            if (!selfClosing && !VOID_TAGS.has(element.tagName)) stack.push(element);
        }
    }

    installCanvas() {
        this.width = 0;
        this.height = 0;
        this.drawn = [];
        this.blobs = [];
        this.getContext = () => ({
            clearRect() {},
            setTransform() {},
            imageSmoothingEnabled: false,
            imageSmoothingQuality: '',
            drawImage: (...args) => this.drawn.push(args),
        });
        this.toBlob = (callback, type, quality) => {
            const blob = { size: 45_000, type, quality };
            this.blobs.push(blob);
            callback(blob);
        };
    }
}

class FakeFile {
    constructor(parts, name, options = {}) {
        this.parts = parts;
        this.name = name;
        this.type = options.type || '';
        this.size = parts.reduce((total, part) => total + (part.size || 0), 0);
    }
}

class FakeDataTransfer {
    constructor() {
        const files = [];
        this.items = { add(file) { files.push(file); } };
        this.files = files;
    }
}

/* The source image a chosen file decodes to, by file name. */
const IMAGE_SIZES = { 'ana-cruz.jpg': { width: 800, height: 600 }, 'tiny.png': { width: 120, height: 90 } };

function setup({ supportsCropping = true } = {}) {
    const document = new Element('body');
    document.ownerDocument = null;
    document.documentElement = new Element('html');
    document.body = document;
    document.activeElement = document.body;
    document.readyState = 'complete';
    document.createElement = tagName => {
        const element = new Element(tagName);
        element.ownerDocument = document;
        created.push(element);
        return element;
    };

    const objectUrls = [];
    const created = [];
    const windowListeners = {};
    const window = {
        devicePixelRatio: 1,
        addEventListener(type, handler) {
            (windowListeners[type] = windowListeners[type] || []).push(handler);
        },
        requestAnimationFrame(callback) { callback(); return 1; },
        URL: {
            createObjectURL(blob) { objectUrls.push(blob); return `blob:${objectUrls.length}`; },
            revokeObjectURL() {},
        },
        Image: class {
            set src(url) {
                this._src = url;
                const index = Number(url.replace('blob:', '')) - 1;
                const size = IMAGE_SIZES[objectUrls[index] && objectUrls[index].name] || { width: 0, height: 0 };
                this.width = size.width;
                this.height = size.height;
                if (size.width) this.onload();
                else if (this.onerror) this.onerror();
            }
            get src() { return this._src; }
        },
    };
    if (supportsCropping) {
        window.File = FakeFile;
        window.DataTransfer = FakeDataTransfer;
    }

    runInNewContext(script, { window, document, console });

    const fire = (type, event = {}) =>
        (windowListeners[type] || []).forEach(handler => handler(event));
    return { window, document, objectUrls, created, fire };
}

function photoField(attributes = {}) {
    const field = new Element('div');
    field.setAttribute('data-nx-crop-field', '');
    const input = new Element('input');
    input.setAttribute('type', 'file');
    input.setAttribute('name', 'photo');
    input.setAttribute('data-nx-crop', '');
    Object.entries(attributes).forEach(([name, value]) => input.setAttribute(name, value));
    const preview = new Element('img');
    preview.setAttribute('data-nx-crop-preview', '');
    preview.hidden = true;
    const status = new Element('p');
    status.setAttribute('data-nx-crop-status', '');
    field.appendChild(input);
    field.appendChild(preview);
    field.appendChild(status);
    return { field, input, preview, status };
}

function choose(input, file) {
    input.files = [file];
    input.dispatch('change');
}

/* ----------------------------------------------------------------- helpers */

/** The stage element of the one shared dialog. */
function stageOf(document) { return document.querySelector('[data-nx-crop-stage]'); }

/**
 * What a canvas is looking at, read back off its last draw, as a fraction of the
 * source image — so the frame and the thumbnail can be compared even though they
 * draw differently: the frame places a scaled image at an offset (5 arguments),
 * the thumbnail names the source rectangle it copies (9).
 */
function framing(canvas, image, frameWidth) {
    const drawn = canvas.drawn.at(-1);
    if (drawn.length >= 9) {
        // The thumbnail names the source rectangle it copies, in image pixels.
        return { x: drawn[1] / image.width, y: drawn[2] / image.height, span: drawn[3] / image.width };
    }
    // The frame places the whole image at an offset, scaled: the part it shows
    // is the frame's own width divided by that scale.
    const scale = drawn[3] / image.width;
    return {
        x: (-drawn[1] / scale) / image.width,
        y: (-drawn[2] / scale) / image.height,
        span: (frameWidth / scale) / image.width,
    };
}

/** Open the dialog once so it exists, then reopen it at a new stage width. */
function reopenAt(input, file, document, width) {
    choose(input, file);
    document.querySelectorAll('[data-nx-crop-close]')[1].dispatch('click');
    stageOf(document)._width = width;
    choose(input, file);
    return stageOf(document);
}

const PHOTO = { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 };
const SOURCE = { width: 800, height: 600 };

/* ------------------------------------------------------------------ geometry */

test('the minimum scale is the one that still covers the frame', () => {
    const { geometry } = setup().window.nexusImageCropper;

    // 800x600 into a 320x320 frame: the height is the binding edge.
    assert.equal(geometry.minScaleFor({ width: 800, height: 600 }, { width: 320, height: 320 }), 320 / 600);
    // A tall image is bound by its width instead.
    assert.equal(geometry.minScaleFor({ width: 300, height: 900 }, { width: 320, height: 320 }), 320 / 300);
});

test('an offset can never drag bare canvas into the frame', () => {
    const { geometry } = setup().window.nexusImageCropper;
    const clamp = geometry.clampOffset;

    assert.equal(clamp(-500, 1000, 320), -500, 'free while the image overhangs both sides');
    assert.equal(clamp(-1000, 1000, 320), -680, 'stopped at the far edge');
    assert.equal(clamp(200, 1000, 320), 0, 'stopped at the near edge');
    assert.equal(clamp(90, 200, 320), 60, 'an image smaller than the frame is centred');
});

test('the export never upscales past what the source can supply', () => {
    const { geometry } = setup().window.nexusImageCropper;
    const frame = { width: 320, height: 320 };

    // Objects come back from another VM realm, so their fields are compared
    // rather than their prototypes.
    // 800x600 covers a 320px frame with 600 source pixels to spare.
    assert.deepEqual({ ...geometry.outputSize(frame, 320 / 600, 640) }, { width: 600, height: 600 });
    // A large source is capped at the requested output size.
    assert.deepEqual({ ...geometry.outputSize(frame, 320 / 4000, 640) }, { width: 640, height: 640 });
    // A portrait frame keeps its ratio.
    assert.deepEqual(
        { ...geometry.outputSize({ width: 300, height: 400 }, 0.5, 600) },
        { width: 600, height: 800 }
    );
});

test('the exported region is the part of the image inside the frame', () => {
    const { geometry } = setup().window.nexusImageCropper;

    const rect = geometry.sourceRect({
        scale: 2, offsetX: -100, offsetY: -40, frame: { width: 320, height: 320 },
    });

    assert.deepEqual({ ...rect }, { x: 50, y: 20, width: 160, height: 160 });
});

test('the frame follows the requested ratio', () => {
    const { geometry } = setup().window.nexusImageCropper;

    assert.deepEqual({ ...geometry.frameFor(320, 1) }, { width: 320, height: 320 });
    assert.deepEqual({ ...geometry.frameFor(320, 1.5) }, { width: 320, height: 213 });
});

test('the stored name keeps the person\'s own filename with a jpeg extension', () => {
    const { geometry } = setup().window.nexusImageCropper;

    assert.equal(geometry.outputName('Ana Cruz.HEIC'), 'Ana Cruz.jpg');
    assert.equal(geometry.outputName('photo'), 'photo.jpg');
    assert.equal(geometry.outputName('../../etc/passwd.jpg'), '..-..-etc-passwd.jpg');
});

/* -------------------------------------------------------------- enhancement */

test('a photo field is bound once, however often enhance runs', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);

    window.nexusImageCropper.enhance(document);
    window.nexusImageCropper.enhance(document);

    assert.equal(input.dataset.nxCropBound, '1');
    assert.equal(input.listeners.change.length, 1);
});

test('a file that is not an image is left for the server to refuse', () => {
    const { document, window } = setup();
    const { input, status } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'roster.pdf', type: 'application/pdf', size: 900 });

    assert.match(status.textContent, /not an image/);
    assert.equal(input.files.length, 1, 'the selection is untouched');
});

test('a browser that cannot crop uploads the original instead of failing', () => {
    const { document, window } = setup({ supportsCropping: false });
    const { input, status } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 4_000_000 });

    assert.match(status.textContent, /cannot crop/);
    assert.equal(input.files[0].name, 'ana-cruz.jpg');
});

test('a file that will not decode is left alone and says so', () => {
    const { document, window } = setup();
    const { input, status } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'corrupt.jpg', type: 'image/jpeg', size: 10 });

    assert.match(status.textContent, /could not be read as an image/);
});

/* -------------------------------------------------------------------- dialog */

test('choosing a photo opens the cropper with the wording the field asked for', () => {
    const { document, window } = setup();
    const { input } = photoField({
        'data-nx-crop-label': 'Crop Ana\'s photo',
        'data-nx-crop-shape': 'circle',
    });
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });

    const dialog = document.querySelector('.nx-crop-dialog');
    assert.equal(dialog.hidden, false);
    assert.equal(dialog.querySelector('#nx-crop-title').textContent, 'Crop Ana\'s photo');
    assert.equal(document.documentElement.classList.contains('nx-crop-open'), true);
    assert.equal(dialog.querySelector('[data-nx-crop-guide]').hidden, false, 'a circle guide for a round avatar');
});

test('applying writes the cropped jpeg back into the same input', () => {
    const { document, window } = setup();
    const { input, preview, status } = photoField({ 'data-nx-crop-shape': 'circle' });
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    const dialog = document.querySelector('.nx-crop-dialog');
    dialog.querySelector('[data-nx-crop-apply]').dispatch('click');

    assert.equal(input.files.length, 1);
    assert.equal(input.files[0].name, 'ana-cruz.jpg', 'the form field and its validators are unchanged');
    assert.equal(input.files[0].type, 'image/jpeg');
    assert.ok(input.files[0] instanceof window.File);
    assert.equal(preview.hidden, false);
    assert.match(status.textContent, /600×600/, 'the source is not upscaled past its own pixels');
    assert.match(status.textContent, /44 KB/);
    assert.equal(dialog.hidden, true);
});

test('the export canvas is the size the field asked for', () => {
    const { document, window, created } = setup();
    const { input } = photoField({ 'data-nx-crop-size': '256' });
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    document.querySelector('.nx-crop-dialog [data-nx-crop-apply]').dispatch('click');

    // The export canvas is built off-document, so it is the last one created.
    const output = created.filter(el => el.tagName === 'canvas').at(-1);
    assert.equal(output.width, 256);
    assert.equal(output.height, 256);
    assert.equal(output.blobs[0].type, 'image/jpeg');
});

test('cancelling drops the selection rather than uploading it uncropped', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    const dialog = document.querySelector('.nx-crop-dialog');
    dialog.querySelectorAll('[data-nx-crop-close]')[0].dispatch('click');

    assert.equal(input.value, '');
    assert.equal(dialog.hidden, true);
    assert.equal(document.documentElement.classList.contains('nx-crop-open'), false);
});

test('Escape closes the dialog the same way Cancel does', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    const dialog = document.querySelector('.nx-crop-dialog');
    dialog.dispatch('keydown', { key: 'Escape' });

    assert.equal(dialog.hidden, true);
    assert.equal(input.value, '');
});

test('dragging moves the photo but never exposes an empty corner', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    const stage = document.querySelector('.nx-crop-dialog [data-nx-crop-stage]');

    stage.dispatch('pointerdown', { clientX: 100, clientY: 100, pointerId: 1 });
    stage.dispatch('pointermove', { clientX: 4000, clientY: -4000, pointerId: 1 });
    stage.dispatch('pointerup', { pointerId: 1 });

    const drawn = stage.querySelector('canvas').drawn.at(-1);
    // drawImage(image, offsetX, offsetY, width, height): the image still spans
    // the whole 320px stage on both axes after an absurd drag.
    assert.ok(drawn[1] <= 0 && drawn[1] + drawn[3] >= 320, `x offset ${drawn[1]} span ${drawn[3]}`);
    assert.ok(drawn[2] <= 0 && drawn[2] + drawn[4] >= 320, `y offset ${drawn[2]} span ${drawn[4]}`);
});

test('the wheel zooms in towards the pointer and stops at the frame fill', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    const stage = document.querySelector('.nx-crop-dialog [data-nx-crop-stage]');
    const canvas = stage.querySelector('canvas');

    const before = canvas.drawn.at(-1)[3];
    stage.dispatch('wheel', { deltaY: -400, clientX: 160, clientY: 160 });
    const after = canvas.drawn.at(-1)[3];

    assert.ok(after > before, `zoomed from ${before} to ${after}`);
    // Zooming out past the point where the image covers the frame is refused.
    for (let step = 0; step < 40; step += 1) stage.dispatch('wheel', { deltaY: 400, clientX: 160, clientY: 160 });
    const smallest = canvas.drawn.at(-1)[3];
    assert.ok(smallest >= 320 - 0.001, `the frame stays covered at ${smallest}`);
});

test('reset returns to the framing the photo arrived with', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    const dialog = document.querySelector('.nx-crop-dialog');
    const canvas = dialog.querySelector('[data-nx-crop-canvas]');
    dialog.querySelector('[data-nx-crop-stage]').dispatch('wheel', { deltaY: -600, clientX: 40, clientY: 40 });
    const zoomed = canvas.drawn.at(-1)[3];

    dialog.querySelector('[data-nx-crop-reset]').dispatch('click');

    assert.ok(canvas.drawn.at(-1)[3] < zoomed, 'back to the minimum scale');
    assert.equal(canvas.drawn.at(-1)[1], 0, 'centred horizontally, as it opened');
});

test('one dialog serves every field on the screen', () => {
    const { document, window } = setup();
    const first = photoField();
    const second = photoField();
    document.body.appendChild(first.field);
    document.body.appendChild(second.field);
    window.nexusImageCropper.enhance(document);

    choose(first.input, { name: 'ana-cruz.jpg', type: 'image/jpeg', size: 3_000_000 });
    document.querySelector('.nx-crop-dialog [data-nx-crop-apply]').dispatch('click');
    choose(second.input, { name: 'tiny.png', type: 'image/png', size: 4_000 });

    assert.equal(document.querySelectorAll('.nx-crop-dialog').length, 1);
    document.querySelector('.nx-crop-dialog [data-nx-crop-apply]').dispatch('click');
    assert.equal(second.input.files[0].name, 'tiny.jpg');
});

test('a small photo is cropped at its own resolution, not blown up', () => {
    const { document, window } = setup();
    const { input, status } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, { name: 'tiny.png', type: 'image/png', size: 4_000 });
    document.querySelector('.nx-crop-dialog [data-nx-crop-apply]').dispatch('click');

    assert.match(status.textContent, /90×90/);
});

/* ------------------------------------------------------- the frame and the guide */

test('the frame follows the stage the browser laid out, not a fallback', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    const stage = reopenAt(input, PHOTO, document, 440);
    const canvas = stage.querySelector('canvas');

    // Measured while the dialog was still hidden this reads zero, and the crop
    // came out 320px wide inside a 440px stage: a rectangle with an oval guide.
    assert.equal(canvas.width, 440);
    assert.equal(canvas.height, 440);
    assert.equal(stage.style.height, '440px', 'the stage is as tall as it is wide');
    assert.equal(stage.style.aspectRatio, '1');
});

test('a stage the browser sized fractionally still crops a square', () => {
    const { document, window, created } = setup();
    const { input } = photoField({ 'data-nx-crop-size': '640' });
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    const stage = reopenAt(input, PHOTO, document, 439.6);
    document.querySelector('.nx-crop-dialog [data-nx-crop-apply]').dispatch('click');

    const output = created.filter(el => el.tagName === 'canvas').at(-1);
    assert.equal(output.width, output.height, 'a round avatar cannot come out of a rectangle');
    assert.equal(output.width, 600, 'the source is not upscaled past its own pixels');
});

test('a field that asks for a rectangle gets a rectangle frame', () => {
    const { document, window } = setup();
    const { input } = photoField({ 'data-nx-crop-ratio': '1.5' });
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    const stage = reopenAt(input, PHOTO, document, 450);

    assert.equal(stage.style.aspectRatio, '1.5');
    assert.equal(stage.style.height, '300px');
    assert.equal(stage.querySelector('canvas').width, 450);
    assert.equal(stage.querySelector('canvas').height, 300);
    assert.equal(document.querySelector('[data-nx-crop-guide]').hidden, true, 'no circle over a rectangle');
});

test('the live result is round for an avatar and square for anything else', () => {
    for (const [shape, expectRound] of [['circle', true], ['', false]]) {
        const { document, window } = setup();
        const { input } = photoField(shape ? { 'data-nx-crop-shape': shape } : {});
        document.body.appendChild(input.parentNode);
        window.nexusImageCropper.enhance(document);

        choose(input, PHOTO);

        const result = document.querySelector('[data-nx-crop-result]');
        assert.equal(result.classList.contains('is-circle'), expectRound, `shape "${shape}"`);
        assert.equal(result.hidden, false);
    }
});

test('the thumbnail shows the same crop the frame is holding', () => {
    const { document, window } = setup();
    const { input } = photoField({ 'data-nx-crop-shape': 'circle' });
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, PHOTO);
    const stage = stageOf(document);
    stage.dispatch('pointerdown', { clientX: 160, clientY: 160, pointerId: 1 });
    stage.dispatch('pointermove', { clientX: 120, clientY: 140, pointerId: 1 });
    stage.dispatch('pointerup', { pointerId: 1 });

    const thumb = document.querySelector('[data-nx-crop-thumb]');
    assert.equal(thumb.width, thumb.height, 'the avatar preview is square');

    const shown = framing(thumb, SOURCE);
    const framed = framing(stage.querySelector('canvas'), SOURCE, stage.clientWidth);
    for (const axis of ['x', 'y', 'span']) {
        assert.ok(
            Math.abs(shown[axis] - framed[axis]) < 0.0001,
            `${axis}: the thumbnail shows ${shown[axis]}, the frame holds ${framed[axis]}`
        );
    }
});

/* ------------------------------------------------------------------ controls */

test('the zoom buttons step the crop and give up at both ends', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, PHOTO);
    const dialog = document.querySelector('.nx-crop-dialog');
    const canvas = dialog.querySelector('[data-nx-crop-canvas]');
    const slider = dialog.querySelector('[data-nx-crop-zoom]');
    const zoomOut = dialog.querySelector('[data-nx-crop-zoom-out]');
    const zoomIn = dialog.querySelector('[data-nx-crop-zoom-in]');

    const before = canvas.drawn.at(-1)[3];
    zoomOut.dispatch('click');
    assert.equal(canvas.drawn.at(-1)[3], before, 'already as far out as the frame allows');
    assert.equal(zoomOut.disabled, true);

    zoomIn.dispatch('click');
    assert.ok(canvas.drawn.at(-1)[3] > before, 'zoomed in');
    assert.equal(zoomOut.disabled, false);
    assert.equal(Number(slider.value) > 0, true, 'the slider follows the buttons');
});

test('the arrow keys nudge the photo, and stop at the edge of the frame', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, PHOTO);
    const dialog = document.querySelector('.nx-crop-dialog');
    const canvas = dialog.querySelector('[data-nx-crop-canvas]');

    dialog.dispatch('keydown', { key: 'ArrowLeft' });
    assert.equal(canvas.drawn.at(-1)[1], -8, 'one nudge is 8px, fine enough to frame a face');

    dialog.dispatch('keydown', { key: 'ArrowLeft', shiftKey: true });
    assert.equal(canvas.drawn.at(-1)[1], -40, 'Shift takes a bigger step');

    for (let step = 0; step < 60; step += 1) dialog.dispatch('keydown', { key: 'ArrowLeft' });
    // 800x600 at the frame-fill scale spans 426.7px across a 320px frame.
    assert.ok(canvas.drawn.at(-1)[1] >= -107, `clamped at ${canvas.drawn.at(-1)[1]}`);

    dialog.dispatch('keydown', { key: '0' });
    assert.equal(canvas.drawn.at(-1)[1], 0, 'zero returns to the opening framing');
    assert.equal(canvas.drawn.at(-1)[2], 0);

    dialog.dispatch('keydown', { key: 'ArrowDown' });
    // 800x600 at the frame-fill scale is exactly 320px tall, so there is no
    // vertical room: the nudge is refused rather than exposing bare canvas.
    assert.equal(canvas.drawn.at(-1)[2], 0, 'a nudge with nowhere to go stays put');
});

test('a pinch zooms and pans with the two fingers', () => {
    const { document, window } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, PHOTO);
    const stage = stageOf(document);
    const canvas = stage.querySelector('canvas');

    stage.dispatch('pointerdown', { clientX: 100, clientY: 160, pointerId: 1 });
    const before = canvas.drawn.at(-1)[3];
    stage.dispatch('pointerdown', { clientX: 220, clientY: 160, pointerId: 2 });
    stage.dispatch('pointermove', { clientX: 340, clientY: 160, pointerId: 2 });

    const after = canvas.drawn.at(-1)[3];
    assert.ok(after > before * 1.9, `fingers apart doubled the zoom: ${before} -> ${after}`);

    stage.dispatch('pointermove', { clientX: 240, clientY: 160, pointerId: 2 });
    assert.ok(canvas.drawn.at(-1)[3] < after, 'fingers together zooms back out');
    assert.ok(canvas.drawn.at(-1)[3] >= 320 - 0.001, 'never far enough out to show bare canvas');

    stage.dispatch('pointerup', { pointerId: 2 });
    stage.dispatch('pointerup', { pointerId: 1 });
});

test('a rotated or resized window keeps the framing and the square', () => {
    const { document, window, fire } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, PHOTO);
    const stage = stageOf(document);
    stage.dispatch('pointerdown', { clientX: 160, clientY: 160, pointerId: 1 });
    stage.dispatch('pointermove', { clientX: 100, clientY: 130, pointerId: 1 });
    stage.dispatch('pointerup', { pointerId: 1 });

    const canvas = stage.querySelector('canvas');
    const before = framing(canvas, SOURCE, stage.clientWidth);

    stage._width = 480;
    fire('resize');

    assert.equal(canvas.width, 480, 'the frame follows the new stage');
    assert.equal(canvas.height, 480, 'and stays square');
    assert.equal(stage.style.height, '480px');
    const after = framing(canvas, SOURCE, stage.clientWidth);
    assert.ok(Math.abs(after.x - before.x) < 0.0001, `x framing kept: ${before.x} -> ${after.x}`);
    assert.ok(Math.abs(after.y - before.y) < 0.0001, `y framing kept: ${before.y} -> ${after.y}`);
    assert.ok(Math.abs(after.span - before.span) < 0.0001, 'zoom kept');
});

test('a resize while the dialog is closed changes nothing', () => {
    const { document, window, fire } = setup();
    const { input } = photoField();
    document.body.appendChild(input.parentNode);
    window.nexusImageCropper.enhance(document);

    choose(input, PHOTO);
    document.querySelectorAll('[data-nx-crop-close]')[1].dispatch('click');
    stageOf(document)._width = 500;

    assert.doesNotThrow(() => fire('resize'));
});
