// Keep this upload flow isolated from profile and formset image helpers.
(function () {
    'use strict';

    function compressPhoto(file) {
        return new Promise(function (resolve, reject) {
            const url = URL.createObjectURL(file);
            const image = new Image();
            image.onerror = function () {
                URL.revokeObjectURL(url);
                reject(new Error('Image could not be decoded'));
            };
            image.onload = function () {
                URL.revokeObjectURL(url);
                const ratio = Math.min(1, 1200 / image.width, 1200 / image.height);
                const canvas = document.createElement('canvas');
                canvas.width = Math.max(1, Math.round(image.width * ratio));
                canvas.height = Math.max(1, Math.round(image.height * ratio));
                const context = canvas.getContext('2d');
                if (!context) { reject(new Error('Canvas unavailable')); return; }
                context.fillStyle = '#ffffff';
                context.fillRect(0, 0, canvas.width, canvas.height);
                context.drawImage(image, 0, 0, canvas.width, canvas.height);
                canvas.toBlob(function (blob) {
                    if (!blob) { reject(new Error('Image could not be encoded')); return; }
                    const extension = blob.type === 'image/png' ? 'png' : 'jpg';
                    const name = file.name.replace(/\.[^.]*$/, '') + '.' + extension;
                    resolve(new File([blob], name, { type: blob.type, lastModified: Date.now() }));
                }, 'image/jpeg', 0.85);
            };
            image.src = url;
        });
    }

    document.addEventListener('DOMContentLoaded', function () {
        const input = document.getElementById('image-input');
        const preview = document.getElementById('image-preview');
        if (!input || !preview) return;
        let selection = 0;
        let preparing = false;
        const form = input.closest('form');
        form.addEventListener('submit', function (event) {
            if (preparing) event.preventDefault();
        });

        input.addEventListener('change', async function () {
            const currentSelection = ++selection;
            const originals = Array.from(input.files).slice(0, 10);
            preview.textContent = '';
            preparing = true;
            const submit = form.querySelector('button[type="submit"]');
            if (submit) submit.disabled = true;
            try {
                const files = await Promise.all(originals.map(async function (file) {
                    if (file.size <= 2 * 1024 * 1024 || !/^image\/(jpeg|png|webp)$/.test(file.type)) return file;
                    try { return await compressPhoto(file); } catch { return file; }
                }));
                if (currentSelection !== selection) return;
                const transfer = new DataTransfer();
                files.forEach(function (file) {
                    transfer.items.add(file);
                    const item = document.createElement('div');
                    const photo = document.createElement('img');
                    const url = URL.createObjectURL(file);
                    photo.onload = photo.onerror = function () { URL.revokeObjectURL(url); };
                    photo.src = url;
                    photo.alt = file.name;
                    const caption = document.createElement('p');
                    caption.textContent = file.name;
                    item.append(photo, caption);
                    preview.appendChild(item);
                });
                input.files = transfer.files;
            } finally {
                if (currentSelection === selection) {
                    preparing = false;
                    if (submit) submit.disabled = false;
                }
            }
        });
    });
})();
