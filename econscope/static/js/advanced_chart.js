// Chart State Management
const chartState = {
    symbol: null,
    interval: '3M',
    isDrawingMode: false,
    isFullscreen: false,
    indicators: new Set(),
    chart: null,
    mainSeries: null,
    volumeSeries: null,
    drawCanvas: null,
    drawContext: null,
    indicatorSeries: {},
    indicatorsModal: null,
    drawing: {
        isDrawing: false,
        lastX: null,
        lastY: null,
        lines: []
    },
    resizeTimeout: null
};

// Chart Configuration
const chartConfig = {
    layout: {
        background: { color: 'rgb(24, 27, 35)' },
        textColor: 'rgba(255, 255, 255, 0.9)',
    },
    grid: {
        vertLines: { color: 'rgba(255, 255, 255, 0.1)' },
        horzLines: { color: 'rgba(255, 255, 255, 0.1)' },
    },
    crosshair: {
        mode: LightweightCharts.CrosshairMode.Normal,
        vertLine: {
            width: 1,
            color: 'rgba(255, 255, 255, 0.4)',
            style: LightweightCharts.LineStyle.Dotted,
        },
        horzLine: {
            width: 1,
            color: 'rgba(255, 255, 255, 0.4)',
            style: LightweightCharts.LineStyle.Dotted,
        },
    },
    rightPriceScale: {
        borderColor: 'rgba(255, 255, 255, 0.2)',
    },
    timeScale: {
        borderColor: 'rgba(255, 255, 255, 0.2)',
        timeVisible: true,
        secondsVisible: false,
        rightOffset: 12,
    },
    handleScroll: {
        mouseWheel: true,
        pressedMouseMove: true,
        horzTouchDrag: true,
        vertTouchDrag: true,
    },
    handleScale: {
        axisPressedMouseMove: true,
        mouseWheel: true,
        pinch: true,
    },
};

// Initialize Chart
function initializeChart() {
    try {
        const container = document.getElementById('tradingViewChart');
        if (!container) {
            console.error('Chart container not found');
            return;
        }

        // Get initial dimensions from container's parent
        const parentRect = container.parentElement.getBoundingClientRect();
        const width = parentRect.width || 800;
        const height = parentRect.height || 600;

        // Create chart with explicit dimensions
        chartState.chart = LightweightCharts.createChart(container, {
            ...chartConfig,
            width: width,
            height: height,
            layout: {
                ...chartConfig.layout,
                background: { type: 'solid', color: 'rgb(24, 27, 35)' }
            }
        });

        // Init indicators modal
        const modalElement = document.getElementById('indicatorsModal');
        if (modalElement) {
            chartState.indicatorsModal = new bootstrap.Modal(modalElement);
        }

        // Create main series (candlesticks)
        chartState.mainSeries = chartState.chart.addCandlestickSeries({
            upColor: '#26a69a',
            downColor: '#ef5350',
            borderVisible: false,
            wickUpColor: '#26a69a',
            wickDownColor: '#ef5350'
        });

        // Create volume series
        chartState.volumeSeries = chartState.chart.addHistogramSeries({
            priceFormat: { type: 'volume' },
            priceScaleId: '', // Use an empty ID to create a new pane below
        });
        
        // Set volume bar colors and apply pane settings
        chartState.chart.priceScale('').applyOptions({
            scaleMargins: {
                top: 0.85, // 85% margin, bars take 15% of the pane height
                bottom: 0,
            },
        });

        // Initialize drawing canvas
        initializeDrawingCanvas();

        // Set up event listeners
        setupEventListeners();

        // Initial resize to ensure proper dimensions
        handleResize();

        // Load initial data
        const urlParams = new URLSearchParams(window.location.search);
        const initialSymbol = urlParams.get('symbol') || 'AAPL';
        loadChartData(initialSymbol);

    } catch (error) {
        console.error('Error initializing chart:', error);
    }
}

// Drawing Canvas Setup
function initializeDrawingCanvas() {
    chartState.drawCanvas = document.getElementById('drawCanvas');
    chartState.drawContext = chartState.drawCanvas.getContext('2d');
    
    // Set initial canvas size
    resizeDrawCanvas();

    // Drawing event listeners
    chartState.drawCanvas.addEventListener('mousedown', startDrawing);
    chartState.drawCanvas.addEventListener('mousemove', draw);
    chartState.drawCanvas.addEventListener('mouseup', stopDrawing);
    chartState.drawCanvas.addEventListener('mouseleave', stopDrawing);
    
    // Touch events
    chartState.drawCanvas.addEventListener('touchstart', handleTouchStart);
    chartState.drawCanvas.addEventListener('touchmove', handleTouchMove);
    chartState.drawCanvas.addEventListener('touchend', handleTouchEnd);
}

// Canvas Resizing
function resizeDrawCanvas() {
    const chartWrapper = chartState.drawCanvas.parentElement;
    const rect = chartWrapper.getBoundingClientRect();
    
    chartState.drawCanvas.width = rect.width;
    chartState.drawCanvas.height = rect.height;
    
    // Restore drawing context properties
    chartState.drawContext.strokeStyle = '#ffffff';
    chartState.drawContext.lineWidth = 2;
    chartState.drawContext.lineCap = 'round';
    
    // Redraw existing lines
    redrawLines();
}

// Drawing Functions
function startDrawing(e) {
    if (!chartState.isDrawingMode) return;
    e.preventDefault();
    
    const rect = chartState.drawCanvas.getBoundingClientRect();
    chartState.drawing.isDrawing = true;
    chartState.drawing.lastX = e.clientX - rect.left;
    chartState.drawing.lastY = e.clientY - rect.top;
}

function draw(e) {
    if (!chartState.drawing.isDrawing || !chartState.isDrawingMode) return;
    e.preventDefault();
    
    const rect = chartState.drawCanvas.getBoundingClientRect();
    const currentX = e.clientX - rect.left;
    const currentY = e.clientY - rect.top;
    
    chartState.drawContext.beginPath();
    chartState.drawContext.moveTo(chartState.drawing.lastX, chartState.drawing.lastY);
    chartState.drawContext.lineTo(currentX, currentY);
    chartState.drawContext.stroke();
    
    // Save the line
    chartState.drawing.lines.push({
        x1: chartState.drawing.lastX,
        y1: chartState.drawing.lastY,
        x2: currentX,
        y2: currentY
    });
    
    chartState.drawing.lastX = currentX;
    chartState.drawing.lastY = currentY;
}

function stopDrawing() {
    chartState.drawing.isDrawing = false;
}

function redrawLines() {
    chartState.drawContext.clearRect(0, 0, chartState.drawCanvas.width, chartState.drawCanvas.height);
    
    for (const line of chartState.drawing.lines) {
        chartState.drawContext.beginPath();
        chartState.drawContext.moveTo(line.x1, line.y1);
        chartState.drawContext.lineTo(line.x2, line.y2);
        chartState.drawContext.stroke();
    }
}

// Touch Event Handlers
function handleTouchStart(e) {
    if (!chartState.isDrawingMode) return;
    e.preventDefault();
    
    const touch = e.touches[0];
    const rect = chartState.drawCanvas.getBoundingClientRect();
    
    chartState.drawing.isDrawing = true;
    chartState.drawing.lastX = touch.clientX - rect.left;
    chartState.drawing.lastY = touch.clientY - rect.top;
}

function handleTouchMove(e) {
    if (!chartState.drawing.isDrawing || !chartState.isDrawingMode) return;
    e.preventDefault();
    
    const touch = e.touches[0];
    const rect = chartState.drawCanvas.getBoundingClientRect();
    const currentX = touch.clientX - rect.left;
    const currentY = touch.clientY - rect.top;
    
    chartState.drawContext.beginPath();
    chartState.drawContext.moveTo(chartState.drawing.lastX, chartState.drawing.lastY);
    chartState.drawContext.lineTo(currentX, currentY);
    chartState.drawContext.stroke();
    
    chartState.drawing.lines.push({
        x1: chartState.drawing.lastX,
        y1: chartState.drawing.lastY,
        x2: currentX,
        y2: currentY
    });
    
    chartState.drawing.lastX = currentX;
    chartState.drawing.lastY = currentY;
}

function handleTouchEnd() {
    chartState.drawing.isDrawing = false;
}

// Technical Analysis
function calculateSMA(data, period) {
    const sma = [];
    const window = [];
    for (let i = 0; i < data.length; i++) {
        const price = data[i].close;
        if (price === null || typeof price === 'undefined') {
            sma.push({ time: data[i].time, value: NaN });
            continue;
        }
        
        window.push(price);
        if (window.length > period) {
            window.shift();
        }
        
        if (window.length === period) {
            const sum = window.reduce((a, b) => a + b, 0);
            sma.push({ time: data[i].time, value: sum / period });
        } else {
            sma.push({ time: data[i].time, value: NaN });
        }
    }
    return sma;
}

function calculateEMA(data, period) {
    const multiplier = 2 / (period + 1);
    const result = [];
    let ema = null;

    for (let i = 0; i < data.length; ++i) {
        const price = data[i].close ?? data[i].value;
        if (price === null || typeof price === 'undefined') {
            result.push({time: data[i].time, value: NaN});
            continue;
        }

        if (ema === null) {
            ema = price;
        } else {
            ema = (price - ema) * multiplier + ema;
        }
        
        result.push({time: data[i].time, value: ema});
    }

    return result;
}

function calculateRSI(data, period = 14) {
    const result = [];
    let lastAvgGain = null;
    let lastAvgLoss = null;

    for (let i = 0; i < data.length; i++) {
        if (i === 0) {
            result.push({ time: data[i].time, value: NaN });
            continue;
        }

        const change = data[i].close - data[i - 1].close;
        const gain = Math.max(0, change);
        const loss = Math.abs(Math.min(0, change));

        if (i < period) {
            result.push({ time: data[i].time, value: NaN });
            continue;
        }

        if (i === period) {
            let sumGain = 0;
            let sumLoss = 0;
            for (let j = 1; j <= period; j++) {
                const pastChange = data[j].close - data[j - 1].close;
                sumGain += Math.max(0, pastChange);
                sumLoss += Math.abs(Math.min(0, pastChange));
            }
            lastAvgGain = sumGain / period;
            lastAvgLoss = sumLoss / period;
        } else {
            lastAvgGain = (lastAvgGain * (period - 1) + gain) / period;
            lastAvgLoss = (lastAvgLoss * (period - 1) + loss) / period;
        }

        if (lastAvgLoss === 0) {
            result.push({ time: data[i].time, value: 100 });
        } else {
            const rs = lastAvgGain / lastAvgLoss;
            const rsiValue = 100 - (100 / (1 + rs));
            result.push({ time: data[i].time, value: rsiValue });
        }
    }
    return result;
}

function calculateMACD(data) {
    const ema12 = calculateEMA(data, 12);
    const ema26 = calculateEMA(data, 26);
    const macdLine = [];
    
    // Calculate MACD line
    for (let i = 0; i < data.length; i++) {
        if (ema12[i].value === null || ema26[i].value === null) {
            macdLine.push({ time: data[i].time, value: null });
        } else {
            macdLine.push({
                time: data[i].time,
                value: ema12[i].value - ema26[i].value
            });
        }
    }

    const signalLine = calculateEMA(macdLine.map(d => ({time: d.time, value: d.value, close: d.value})), 9);

    const histogram = [];
    for (let i = 0; i < data.length; i++) {
        if (macdLine[i].value === null || signalLine[i].value === null) {
            histogram.push({ time: data[i].time, value: null });
        } else {
            const histValue = macdLine[i].value - signalLine[i].value;
            const color = histValue >= 0 ? 'rgba(38, 166, 154, 0.5)' : 'rgba(239, 83, 80, 0.5)';
            histogram.push({
                time: data[i].time,
                value: histValue,
                color: color
            });
        }
    }

    return { macd: macdLine, signal: signalLine, histogram: histogram };
}

function calculateBollingerBands(data, period = 20, stdDevMultiplier = 2) {
    const upper = [];
    const lower = [];
    const middle = [];
    const window = [];

    for (let i = 0; i < data.length; i++) {
        const price = data[i].close;
        if (price === null || typeof price === 'undefined') {
            middle.push({ time: data[i].time, value: NaN });
            upper.push({ time: data[i].time, value: NaN });
            lower.push({ time: data[i].time, value: NaN });
            continue;
        }

        window.push(price);
        if (window.length > period) {
            window.shift();
        }

        const mean = window.reduce((a, b) => a + b, 0) / window.length;
        middle.push({ time: data[i].time, value: mean });

        if (window.length < 2) {
            upper.push({ time: data[i].time, value: NaN });
            lower.push({ time: data[i].time, value: NaN });
        } else {
            const squareDiffs = window.map(value => (value - mean) ** 2);
            const avgSquareDiff = squareDiffs.reduce((a, b) => a + b, 0) / window.length;
            const stdDev = Math.sqrt(avgSquareDiff);
            
            upper.push({ time: data[i].time, value: mean + stdDev * stdDevMultiplier });
            lower.push({ time: data[i].time, value: mean - stdDev * stdDevMultiplier });
        }
    }
    return { middle, upper, lower };
}

// Update Technical Analysis
function updateTechnicalAnalysis(data) {
    const maAnalysis = document.getElementById('maAnalysis');
    const technicalAnalysis = document.getElementById('technicalAnalysis');
    const pivotPoints = document.getElementById('pivotPoints');

    if (!data || data.length === 0) return;

    const lastCandle = data[data.length - 1];
    const prevCandle = data[data.length - 2];

    // Calculate SMA and EMA
    const sma20 = calculateSMA(data, 20);
    const ema50 = calculateEMA(data, 50);
    const lastSMA = sma20[sma20.length - 1].value;
    const lastEMA = ema50[ema50.length - 1].value;

    // Calculate RSI
    const rsi = calculateRSI(data);
    const lastRSI = rsi[rsi.length - 1].value;

    // Calculate MACD
    const macdData = calculateMACD(data);
    const lastMACD = macdData.macd[macdData.macd.length - 1].value;
    const lastSignal = macdData.signal[macdData.signal.length - 1].value;

    // Moving Averages Analysis
    let maHTML = '';
    maHTML += createAnalysisItem('SMA(20)', lastCandle.close > lastSMA ? 'Buy' : 'Sell', lastSMA.toFixed(2));
    maHTML += createAnalysisItem('EMA(50)', lastCandle.close > lastEMA ? 'Buy' : 'Sell', lastEMA.toFixed(2));
    if (maAnalysis) maAnalysis.innerHTML = maHTML;

    // Technical Indicators Analysis
    let taHTML = '';
    taHTML += createAnalysisItem('RSI(14)', getRSISignal(lastRSI), lastRSI.toFixed(2));
    taHTML += createAnalysisItem('MACD', lastMACD > lastSignal ? 'Buy' : 'Sell', lastMACD.toFixed(2));
    if (technicalAnalysis) technicalAnalysis.innerHTML = taHTML;

    // Pivot Points
    const pivots = calculatePivotPoints(lastCandle);
    let pivotHTML = '';
    pivotHTML += createAnalysisItem('R1', pivots.r1 > lastCandle.close ? 'Resistance' : 'Support', pivots.r1.toFixed(2));
    pivotHTML += createAnalysisItem('PP', '', pivots.pp.toFixed(2));
    pivotHTML += createAnalysisItem('S1', pivots.s1 < lastCandle.close ? 'Support' : 'Resistance', pivots.s1.toFixed(2));
    if (pivotPoints) pivotPoints.innerHTML = pivotHTML;
}

function createAnalysisItem(label, signal, value) {
    const signalClass = signal === 'Buy' ? 'text-success' : 
                       signal === 'Sell' ? 'text-danger' : 
                       signal === 'Neutral' ? 'text-warning' : '';
    return `
        <div class="analysis-item">
            <span>${label}</span>
            <span class="d-flex align-items-center gap-2">
                ${signal ? `<span class="${signalClass}">${signal}</span>` : ''}
                <strong>${value}</strong>
            </span>
        </div>
    `;
}

function getRSISignal(rsi) {
    if (rsi > 70) return 'Sell';
    if (rsi < 30) return 'Buy';
    return 'Neutral';
}

function calculatePivotPoints(candle) {
    const pp = (candle.high + candle.low + candle.close) / 3;
    const r1 = (2 * pp) - candle.low;
    const s1 = (2 * pp) - candle.high;
    return { pp, r1, s1 };
}

// Chart Resizing
function handleResize() {
    if (chartState.resizeTimeout) {
        clearTimeout(chartState.resizeTimeout);
    }

    chartState.resizeTimeout = setTimeout(() => {
        try {
            const container = document.getElementById('tradingViewChart');
            if (!container || !chartState.chart) return;

            const parentRect = container.parentElement.getBoundingClientRect();
            const width = parentRect.width;
            const height = parentRect.height;

            if (width > 0 && height > 0) {
                chartState.chart.resize(width, height);
                console.log('Chart resized to:', width, height);
            }

            if (chartState.drawCanvas) {
                resizeDrawCanvas();
            }
        } catch (error) {
            console.error('Error in handleResize:', error);
        }
    }, 100);
}

// Window resize event listener
window.addEventListener('resize', handleResize);

// Symbol Search
function setupSymbolSearch() {
    const searchInput = document.getElementById('symbolSearch');
    const searchButton = document.getElementById('searchButton');
    const searchResults = document.getElementById('searchResults');
    
    if (!searchInput || !searchButton) {
        console.error('Search elements not found');
        return;
    }
    
    searchButton.addEventListener('click', () => {
        const symbol = searchInput.value.trim();
        if (symbol) {
            loadChartData(symbol);
            searchResults.innerHTML = '';
            searchResults.style.display = 'none';
        }
    });
    
    searchInput.addEventListener('keypress', (e) => {
        if (e.key === 'Enter') {
            const symbol = searchInput.value.trim();
            if (symbol) {
                loadChartData(symbol);
                searchResults.innerHTML = '';
                searchResults.style.display = 'none';
            }
        }
    });

    // Add search results display
    searchInput.addEventListener('input', debounce(async () => {
        const query = searchInput.value.trim();
        if (query.length < 2) {
            searchResults.innerHTML = '';
            searchResults.style.display = 'none';
            return;
        }

        try {
            const response = await fetch(`/api/crypto/search?q=${encodeURIComponent(query)}`);
            const data = await response.json();
            
            if (data && data.length > 0) {
                searchResults.innerHTML = '';
                
                data.slice(0, 10).forEach(item => {
                    const resultItem = document.createElement('div');
                    resultItem.classList.add('search-result-item');
                    
                    resultItem.innerHTML = `
                        <span class="symbol">${item.symbol}</span>
                        <span class="company">${item.name}</span>
                    `;
                    
                    resultItem.addEventListener('click', () => {
                        searchInput.value = item.symbol;
                        loadChartData(item.symbol);
                        searchResults.innerHTML = '';
                        searchResults.style.display = 'none';
                    });
                    
                    searchResults.appendChild(resultItem);
                });
                
                searchResults.style.display = 'block';
            } else {
                searchResults.innerHTML = '<div class="search-result-item">No results found</div>';
                searchResults.style.display = 'block';
            }
        } catch (error) {
            console.error('Error searching:', error);
            searchResults.innerHTML = '<div class="search-result-item">Error searching</div>';
            searchResults.style.display = 'block';
        }
    }, 300));
    
    // Hide search results when clicking outside
    document.addEventListener('click', (e) => {
        if (!searchInput.contains(e.target) && !searchResults.contains(e.target)) {
            searchResults.style.display = 'none';
        }
    });
}

// Debounce function to limit API calls
function debounce(func, wait) {
    let timeout;
    return function(...args) {
        clearTimeout(timeout);
        timeout = setTimeout(() => func.apply(this, args), wait);
    };
}

// Chart Data Loading
async function loadChartData(symbol) {
    try {
        if (!symbol) {
            console.error('No symbol provided');
            return;
        }
        
        symbol = symbol.toUpperCase();
        chartState.symbol = symbol;

        const response = await fetch(`/api/chart_data/${symbol}/${chartState.interval}`);
        if (!response.ok) throw new Error('Failed to fetch data');
        
        const data = await response.json();
        
        // Check for error in response
        if (data.error) {
            throw new Error(data.error);
        }
        
        // Validate data structure
        if (!data.candles || !Array.isArray(data.candles) || !data.candles.length) {
            throw new Error('Invalid data format received');
        }

        // Update chart data
        if (chartState.mainSeries) {
            const candlestickData = data.candles.map(candle => ({
                time: candle.time,
                open: candle.open,
                high: candle.high,
                low: candle.low,
                close: candle.close,
                volume: candle.volume || 0
            }));
            chartState.mainSeries.setData(candlestickData);
        }

        // Update volume data with colors
        if (chartState.volumeSeries) {
            const volumeData = data.candles.map(candle => ({
                time: candle.time,
                value: candle.volume,
                color: candle.close >= candle.open ? 'rgba(38, 166, 154, 0.5)' : 'rgba(239, 83, 80, 0.5)',
            }));
            chartState.volumeSeries.setData(volumeData);
        }

        // Calculate and update indicators
        if (data.candles.length > 0) {
            updateIndicators(data.candles);
            updateTechnicalAnalysis(data.candles);
        }

        // Update symbol info with the last candle
        const lastCandle = data.candles[data.candles.length - 1];
        updateSymbolInfo(data.symbol || symbol, lastCandle);

        // Fit content
        if (chartState.chart && chartState.chart.timeScale) {
            chartState.chart.timeScale().fitContent();
        }

    } catch (error) {
        console.error('Error loading chart data:', error);
        // Show error to user
        const symbolElement = document.getElementById('currentSymbol');
        if (symbolElement) {
            symbolElement.textContent = `Error: ${error.message}`;
        }
    }
}

function updateIndicators(data) {
    // Remove existing indicators
    Object.values(chartState.indicatorSeries).forEach(series => {
        if (series) {
            try {
                chartState.chart.removeSeries(series);
            } catch (e) {
                console.warn("Could not remove series", series, e);
            }
        }
    });
    chartState.indicatorSeries = {};
    
    let paneIndex = 2;

    // Add new indicators
    chartState.indicators.forEach(indicator => {
        switch (indicator) {
            case 'sma':
                const sma20 = calculateSMA(data, 20);
                chartState.indicatorSeries.sma = chartState.chart.addLineSeries({
                    color: '#2196F3',
                    lineWidth: 1,
                    title: 'SMA 20'
                });
                chartState.indicatorSeries.sma.setData(sma20);
                break;
                
            case 'ema':
                const ema50 = calculateEMA(data, 50);
                chartState.indicatorSeries.ema = chartState.chart.addLineSeries({
                    color: '#FF9800',
                    lineWidth: 1,
                    title: 'EMA 50'
                });
                chartState.indicatorSeries.ema.setData(ema50);
                break;
                
            case 'bb':
                const bbData = calculateBollingerBands(data, 20, 2);
                
                chartState.indicatorSeries.bb_middle = chartState.chart.addLineSeries({
                    color: '#FFC107',
                    lineWidth: 2,
                    title: 'BB Middle'
                });
                chartState.indicatorSeries.bb_middle.setData(bbData.middle);

                chartState.indicatorSeries.bb_upper = chartState.chart.addLineSeries({
                    color: '#2196F3',
                    lineWidth: 1,
                    title: 'BB Upper'
                });
                chartState.indicatorSeries.bb_upper.setData(bbData.upper);
                
                chartState.indicatorSeries.bb_lower = chartState.chart.addLineSeries({
                    color: '#2196F3',
                    lineWidth: 1,
                    title: 'BB Lower'
                });
                chartState.indicatorSeries.bb_lower.setData(bbData.lower);
                break;
                
            case 'rsi':
                const rsi = calculateRSI(data);
                chartState.indicatorSeries.rsi = chartState.chart.addLineSeries({
                    color: '#E91E63',
                    lineWidth: 1,
                    title: 'RSI',
                    pane: paneIndex,
                    scaleMargins: {
                        top: 0.1,
                        bottom: 0.1,
                    },
                });
                chartState.indicatorSeries.rsi.setData(rsi);
                paneIndex++;
                break;
                
            case 'macd':
                const macdData = calculateMACD(data);
                
                // MACD Line
                chartState.indicatorSeries.macd = chartState.chart.addLineSeries({
                    color: '#2196F3',
                    lineWidth: 1,
                    title: 'MACD',
                    pane: paneIndex,
                    scaleMargins: {
                        top: 0.1,
                        bottom: 0.1,
                    },
                });
                chartState.indicatorSeries.macd.setData(macdData.macd);
                
                // Signal Line
                chartState.indicatorSeries.signal = chartState.chart.addLineSeries({
                    color: '#FF9800',
                    lineWidth: 1,
                    title: 'Signal',
                    pane: paneIndex,
                    scaleMargins: {
                        top: 0.1,
                        bottom: 0.1,
                    },
                });
                chartState.indicatorSeries.signal.setData(macdData.signal);
                
                // Histogram
                chartState.indicatorSeries.histogram = chartState.chart.addHistogramSeries({
                    title: 'Histogram',
                    pane: paneIndex,
                    scaleMargins: {
                        top: 0.1,
                        bottom: 0.1,
                    },
                });
                chartState.indicatorSeries.histogram.setData(macdData.histogram);
                paneIndex++;
                break;
        }
    });
}

// Event Listeners
function setupEventListeners() {
    try {
        // Crosshair move event
        chartState.chart.subscribeCrosshairMove(param => {
            const ohlcContainer = document.querySelector('.ohlc-data');
            if (param.time && param.seriesData.size > 0) {
                const data = param.seriesData.get(chartState.mainSeries);
                if (data) {
                    document.getElementById('ohlcOpen').textContent = data.open.toFixed(2);
                    document.getElementById('ohlcHigh').textContent = data.high.toFixed(2);
                    document.getElementById('ohlcLow').textContent = data.low.toFixed(2);
                    document.getElementById('ohlcClose').textContent = data.close.toFixed(2);
                    ohlcContainer.style.display = 'flex';
                }
            } else {
                ohlcContainer.style.display = 'none';
            }
        });

        // Interval buttons
        document.querySelectorAll('[data-interval]').forEach(button => {
            button.addEventListener('click', () => {
                document.querySelector('[data-interval].active')?.classList.remove('active');
                button.classList.add('active');
                chartState.interval = button.dataset.interval;
                if (chartState.symbol) {
                    loadChartData(chartState.symbol);
                }
            });
        });
        
        // Drawing mode toggle
        const drawButton = document.getElementById('toggleDrawings');
        if (drawButton) {
            drawButton.addEventListener('click', () => {
                chartState.isDrawingMode = !chartState.isDrawingMode;
                drawButton.classList.toggle('active');
                if (chartState.drawCanvas) {
                    chartState.drawCanvas.style.pointerEvents = chartState.isDrawingMode ? 'auto' : 'none';
                }
            });
        }
        
        // Fullscreen toggle
        const fullscreenButton = document.getElementById('toggleFullscreen');
        if (fullscreenButton) {
            fullscreenButton.addEventListener('click', toggleFullscreen);
        }
        
        // Indicators modal
        const toggleIndicatorsBtn = document.getElementById('toggleIndicators');
        if (toggleIndicatorsBtn) {
            toggleIndicatorsBtn.addEventListener('click', () => {
                if (chartState.indicatorsModal) {
                    chartState.indicatorsModal.toggle();
                }
            });
        }

        const modalCloseButton = document.querySelector('#indicatorsModal .btn-close');
        if (modalCloseButton) {
            modalCloseButton.addEventListener('click', () => {
                if (chartState.indicatorsModal) {
                    chartState.indicatorsModal.hide();
                }
            });
        }
        
        // Indicator buttons
        document.querySelectorAll('.indicator-btn').forEach(button => {
            button.addEventListener('click', () => {
                const indicator = button.dataset.indicator;
                if (chartState.indicators.has(indicator)) {
                    chartState.indicators.delete(indicator);
                    button.classList.remove('active');
                } else {
                    chartState.indicators.add(indicator);
                    button.classList.add('active');
                }
                updateIndicators(chartState.mainSeries.data());
                toggleIndicatorsBtn.click();
            });
        });
        
        // Add symbol search setup
        setupSymbolSearch();
        
        // ESC key to exit drawing mode
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && chartState.isDrawingMode) {
                chartState.isDrawingMode = false;
                drawButton.classList.remove('active');
                if (chartState.drawCanvas) {
                    chartState.drawCanvas.style.pointerEvents = 'none';
                }
            }
        });
    } catch (error) {
        console.error('Error setting up event listeners:', error);
    }
}

// Fullscreen handling
function toggleFullscreen() {
    const chartApp = document.querySelector('.chart-app');
    
    if (!document.fullscreenElement) {
        chartApp.requestFullscreen().catch(err => {
            alert(`Error attempting to enable full-screen mode: ${err.message} (${err.name})`);
        });
    } else {
        document.exitFullscreen();
    }
}

// Listen for fullscreen changes
function handleFullscreenChange() {
    const chartApp = document.querySelector('.chart-app');
    chartState.isFullscreen = !!document.fullscreenElement;
    chartApp.classList.toggle('fullscreen', chartState.isFullscreen);
    handleResize(); // Recalculate size on fullscreen change
}

// Symbol Info Update
function updateSymbolInfo(symbol, lastCandle) {
    const symbolElement = document.getElementById('currentSymbol');
    const priceChangeElement = document.getElementById('priceChange');
    
    symbolElement.textContent = symbol;
    
    const priceChange = lastCandle.close - lastCandle.open;
    const priceChangePercent = (priceChange / lastCandle.open) * 100;
    
    priceChangeElement.textContent = `${priceChange.toFixed(2)} (${priceChangePercent.toFixed(2)}%)`;
    priceChangeElement.className = 'price-change ' + (priceChange >= 0 ? 'text-success' : 'text-danger');
}

// Initialize on load with error handling
document.addEventListener('DOMContentLoaded', () => {
    try {
        initializeChart();
    } catch (error) {
        console.error('Error during initialization:', error);
    }
}); 