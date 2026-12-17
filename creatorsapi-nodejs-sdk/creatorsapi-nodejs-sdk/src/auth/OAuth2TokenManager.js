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
 * OAuth2TokenManager - Enhanced with persistent caching and auto-refresh
 * Manages OAuth2 token lifecycle including acquisition, caching, and refresh
 */

const superagent = require("superagent");
const TokenCache = require('./TokenCache.js');

/**
 * OAuth2 token manager that handles token acquisition, caching, and automatic refresh
 * Features:
 * - Persistent file-based caching with configurable TTL
 * - Automatic token refresh before expiration
 * - Refresh token support for LWA (v3.x)
 * - In-memory + file-based caching for performance
 * - Automatic retry with exponential backoff
 * @class OAuth2TokenManager
 */
class OAuth2TokenManager {
    /**
     * Creates an OAuth2TokenManager instance
     * @param {OAuth2Config} config - The OAuth2 configuration
     * @param {Object} options - Token manager options
     * @param {boolean} options.enableCache - Enable token caching (default: true)
     * @param {number} options.bufferMs - Buffer time before expiry to refresh (default: 60000ms = 1 minute)
     * @param {number} options.maxRetries - Max retry attempts for token refresh (default: 3)
     * @param {number} options.retryDelayMs - Base delay for retries (default: 1000ms)
     * @param {string} options.cacheDir - Custom cache directory
     * @param {boolean} options.enableFileCache - Enable file-based caching (default: true)
     */
    constructor(config, options = {}) {
        this.config = config;
        this.accessToken = null;
        this.expiresAt = null;
        this.refreshToken = null; // For LWA (v3.x) refresh token support
        
        // Options
        this.enableCache = options.enableCache !== false;
        this.bufferMs = options.bufferMs || 60000; // 1 minute buffer
        this.maxRetries = options.maxRetries || 3;
        this.retryDelayMs = options.retryDelayMs || 1000;
        
        // Initialize cache
        this.cache = new (require('./TokenCache.js'))({
            clientId: config.getCredentialId(),
            cacheDir: options.cacheDir,
            enableFileCache: options.enableFileCache !== false
        });
        
        this.config = config;
    }

    /**
     * Gets a valid OAuth2 access token, refreshing if necessary
     * @returns {Promise<string>} A promise that resolves to a valid access token
     * @throws {Error} If token acquisition fails
     */
    async getToken() {
        // Check in-memory token first
        if (this.isTokenValid()) {
            return this.accessToken;
        }

        // Try to load from cache
        const cacheKey = this.getCacheKey();
        const cached = this.cache.get(this.cache.getCacheKey(this.getCacheKey()));
        
        if (cached && cached.accessToken && cached.expiresAt > Date.now()) {
            this.accessToken = cached.accessToken;
            this.expiresAt = cached.expiresAt;
            this.refreshToken = cached.refreshToken || null;
            if (this.isTokenValid()) {
                return this.accessToken;
            }
        }

        // Need to refresh
        return await this.refreshTokenWithRetry();
    }

    /**
     * Checks if the current token is valid and not expired (with buffer)
     * @returns {boolean} True if the token is valid, false otherwise
     */
    isTokenValid() {
        return this.accessToken && this.expiresAt && Date.now() < (this.expiresAt - this.bufferMs);
    }

    /**
     * Get cache key for this configuration
     * @returns {string} Cache key
     */
    getCacheKey() {
        return `${this.config.getCredentialId()}_${this.config.getVersion()}_${this.config.getScope()}`;
    }

    /**
     * Refreshes the OAuth2 access token with retry logic
     * @returns {Promise<string>} A promise that resolves to the new access token
     * @throws {Error} If token refresh fails after all retries
     */
    async refreshTokenWithRetry() {
        let lastError;
        
        for (let attempt = 1; attempt <= this.maxRetries; attempt++) {
            try {
                const token = await this.refreshToken();
                return token;
            } catch (error) {
                lastError = error;
                
                // Don't retry on authentication errors (401, 403)
                if (error.status === 401 || error.status === 403) {
                    throw error;
                }
                
                if (attempt < this.maxRetries) {
                    const delay = this.retryDelayMs * Math.pow(2, attempt - 1); // Exponential backoff
                    console.warn(`Token refresh failed (attempt ${attempt}/${this.maxRetries}), retrying in ${this.retryDelayMs * Math.pow(2, attempt - 1)}ms:`, error.message);
                    await this.sleep(this.retryDelayMs * Math.pow(2, attempt - 1));
                }
            }
        }
        
        throw lastError;
    }

    /**
     * Sleep utility
     * @param {number} ms - Milliseconds to sleep
     * @returns {Promise<void>}
     */
    sleep(ms) {
        return new Promise(resolve => setTimeout(resolve, ms));
    }

    /**
     * Refreshes the OAuth2 access token using client credentials grant or refresh token
     * @returns {Promise<string>} A promise that resolves to the new access token
     * @throws {Error} If token refresh fails
     */
    async refreshToken() {
        try {
            let response;
            const isLwa = this.config.isLwa();
            
            if (isLwa && this.refreshToken) {
                // LWA (v3.x) - Use refresh token
                const requestBody = new URLSearchParams({
                    'grant_type': 'refresh_token',
                    'client_id': this.config.getCredentialId(),
                    'client_secret': this.config.getCredentialSecret(),
                    'refresh_token': this.refreshToken
                }).toString();

                const response = await superagent
                    .post(this.config.getCognitoEndpoint())
                    .set('Content-Type', 'application/x-www-form-urlencoded')
                    .send(this.refreshToken ? {
                        grant_type: 'refresh_token',
                        client_id: this.config.getCredentialId(),
                        client_secret: this.config.getCredentialSecret(),
                        refresh_token: this.refreshToken
                    } : {
                        grant_type: this.config.getGrantType(),
                        client_id: this.config.getCredentialId(),
                        client_secret: this.config.getCredentialSecret(),
                        scope: this.config.getScope()
                    });
            } else {
                // Cognito (v2.x) or LWA without refresh token - use client credentials
                if (this.config.isLwa()) {
                    // LWA (v3.x) uses JSON body
                    const response = await superagent
                        .post(this.config.getCognitoEndpoint())
                        .set('Content-Type', 'application/json')
                        .send({
                            grant_type: this.config.getGrantType(),
                            client_id: this.config.getCredentialId(),
                            client_secret: this.config.getCredentialSecret(),
                            scope: this.config.getScope()
                        });
                } else {
                    // Cognito (v2.x) uses form-encoded
                    const requestBody = new URLSearchParams({
                        'grant_type': this.config.getGrantType(),
                        'client_id': this.config.getCredentialId(),
                        'client_secret': this.config.getCredentialSecret(),
                        'scope': this.config.getScope()
                    }).toString();

                    response = await superagent
                        .post(this.config.getCognitoEndpoint())
                        .set('Content-Type', 'application/x-www-form-urlencoded')
                        .send(requestBody);
                }
            }

            const data = response.body;
            
            if (!data.access_token) {
                throw new Error('No access token received from OAuth2 endpoint');
            }

            this.accessToken = data.access_token;
            
            // Store refresh token if provided (LWA v3.x)
            if (data.refresh_token) {
                this.refreshToken = data.refresh_token;
            }
            
            // Set expiration time with buffer
            const expiresInMs = Math.max((data.expires_in - Math.floor(this.bufferMs / 1000)) * 1000, 60000); // Min 1 minute
            this.expiresAt = Date.now() + expiresInMs;
            
            // Cache the token
            if (this.enableCache) {
                this.cache.set(this.cache.getCacheKey(this.getCacheKey()), {
                    accessToken: this.accessToken,
                    expiresAt: this.expiresAt,
                    refreshToken: this.refreshToken
                });
            }
            
            return this.accessToken;
        } catch (error) {
            // Clear existing token on failure
            this.clearToken();
            throw error;
        }
    }

    /**
     * Clears the cached token, forcing a refresh on the next getToken() call
     */
    clearToken() {
        this.accessToken = null;
        this.expiresAt = null;
        this.refreshToken = null;
        if (this.enableCache) {
            this.cache.delete(this.cache.getCacheKey(this.getCacheKey()));
        }
    }

    /**
     * Force refresh the token (bypass cache)
     * @returns {Promise<string>} New access token
     */
    async forceRefresh() {
        this.clearToken();
        return await this.getToken();
    }

    /**
     * Get token info for debugging
     * @returns {Object} Token info
     */
    getTokenInfo() {
        return {
            hasAccessToken: !!this.accessToken,
            expiresAt: this.expiresAt,
            isExpired: !this.isTokenValid(),
            hasRefreshToken: !!this.refreshToken,
            cacheStats: this.cache.getStats()
        };
    }
}

module.exports = OAuth2TokenManager;