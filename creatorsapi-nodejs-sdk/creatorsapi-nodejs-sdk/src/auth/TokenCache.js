/**
 * Copyright 2025 Amazon.com, Inc. or its affiliates. All Rights Reserved.
 *
 * Licensed under the Apache License, Version 2.0 (the "License").
 * You may not use this file except in compliance with the License.
 * A copy of the License is located at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * or in the "license" file accompanying this file. This file is distributed
 * on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either
 * express or implied. See the License for the specific language governing
 * permissions and limitations under the License.
 */

/**
 * TokenCache - File-based persistent cache for OAuth2 tokens
 * Supports both access tokens and refresh tokens with automatic expiration handling
 */

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

class TokenCache {
    /**
     * Creates a TokenCache instance
     * @param {Object} options
     * @param {string} options.cacheDir - Directory to store cache files (default: ~/.creatorsapi-cache)
     * @param {string} options.clientId - Client ID used as cache key prefix
     * @param {boolean} options.enableFileCache - Whether to use file-based cache (default: true)
     */
    constructor(options = {}) {
        this.clientId = options.clientId || 'default';
        this.enableFileCache = options.enableFileCache !== false;
        this.cacheDir = options.cacheDir || this.getDefaultCacheDir();
        this.memoryCache = new Map();
        
        // Ensure cache directory exists
        if (this.enableFileCache) {
            this.ensureCacheDir();
        }
    }

    /**
     * Get default cache directory
     * @returns {string}
     */
    getDefaultCacheDir() {
        const homeDir = process.env.HOME || process.env.USERPROFILE || process.env.HOMEPATH || '/tmp';
        return path.join(homeDir, '.creatorsapi-cache');
    }

    /**
     * Ensure cache directory exists
     */
    ensureCacheDir() {
        if (!fs.existsSync(this.cacheDir)) {
            fs.mkdirSync(this.cacheDir, { recursive: true, mode: 0o700 });
        }
    }

    /**
     * Generate cache file path for a given key
     * @param {string} key - Cache key
     * @returns {string} File path
     */
    getCacheFilePath(key) {
        const hash = crypto.createHash('sha256').update(key).digest('hex').substring(0, 16);
        return path.join(this.cacheDir, `${this.clientId}_${hash}.json`);
    }

    /**
     * Generate cache key from config
     * @param {Object} config - OAuth2 config
     * @returns {string} Cache key
     */
    generateCacheKey(config) {
        return `${config.getCredentialId()}_${config.getVersion()}_${config.getScope()}`;
    }

    /**
     * Get cached token data
     * @param {string} key - Cache key
     * @returns {Object|null} Cached token data or null if not found/expired
     */
    get(key) {
        // Check memory cache first
        if (this.memoryCache.has(key)) {
            const cached = this.memoryCache.get(key);
            if (cached && cached.expiresAt > Date.now()) {
                return cached;
            } else {
                this.memoryCache.delete(key);
            }
        }

        // Check file cache
        if (this.enableFileCache) {
            const filePath = this.getCacheFilePath(key);
            if (fs.existsSync(filePath)) {
                try {
                    const data = JSON.parse(fs.readFileSync(filePath, 'utf8'));
                    if (data.expiresAt > Date.now()) {
                        // Also store in memory cache
                        this.memoryCache.set(key, data);
                        return data;
                    } else {
                        // Expired, delete file
                        fs.unlinkSync(filePath);
                    }
                } catch (e) {
                    // Invalid cache file, remove it
                    try { fs.unlinkSync(filePath); } catch (e) {}
                }
            }
        }
        return null;
    }

    /**
     * Store token in cache
     * @param {string} key - Cache key
     * @param {Object} data - Token data { accessToken, expiresAt, refreshToken? }
     */
    set(key, data) {
        // Store in memory cache
        this.memoryCache.set(key, data);

        // Store in file cache
        if (this.enableFileCache) {
            try {
                const filePath = this.getCacheFilePath(key);
                fs.writeFileSync(filePath, JSON.stringify(data), { mode: 0o600 });
            } catch (e) {
                console.warn('Failed to write token cache:', e.message);
            }
        }
    }

    /**
     * Delete cached token
     * @param {string} key - Cache key
     */
    delete(key) {
        this.memoryCache.delete(key);
        if (this.enableFileCache) {
            const filePath = this.getCacheFilePath(key);
            if (fs.existsSync(filePath)) {
                try { fs.unlinkSync(filePath); } catch (e) {}
            }
        }
    }

    /**
     * Clear all cached tokens for this client
     */
    clear() {
        this.memoryCache.clear();
        if (this.enableFileCache && fs.existsSync(this.cacheDir)) {
            const prefix = `${this.clientId}_`;
            fs.readdirSync(this.cacheDir).forEach(file => {
                if (file.startsWith(prefix)) {
                    try { fs.unlinkSync(path.join(this.cacheDir, file)); } catch (e) {}
                }
            });
        }
    }

    /**
     * Get cache statistics
     * @returns {Object} Cache statistics
     */
    getStats() {
        let fileCount = 0;
        let fileSize = 0;
        if (this.enableFileCache && fs.existsSync(this.cacheDir)) {
            const prefix = `${this.clientId}_`;
            const files = fs.readdirSync(this.cacheDir).filter(f => f.startsWith(prefix));
            fileCount = files.length;
            fileSize = files.reduce((sum, file) => {
                try { return sum + fs.statSync(path.join(this.cacheDir, file)).size; } catch (e) { return sum; }
            }, 0);
        }
        return {
            memoryEntries: this.memoryCache.size,
            fileEntries: fileCount,
            fileSizeBytes: fileSize,
            cacheDir: this.cacheDir
        };
    }
}

module.exports = TokenCache;