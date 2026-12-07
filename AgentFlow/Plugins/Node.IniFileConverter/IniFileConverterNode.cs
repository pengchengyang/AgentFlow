// -----------------------------------------------------------------------
// <copyright company="Your Company" file="IniFileConverterNode.cs">
//     Copyright (c) Your Company. All rights reserved.
// </copyright>
// -----------------------------------------------------------------------

using System.Text;
using System.Text.Json;
using AgentFlow.Contracts;
using AgentFlow.Shared.RTS.CFG.Broadcasts;
using AgentFlow.Shared.RTS.CFGS.Broadcasts;
using BroadcastKit;
using BroadcastKit.Contracts;
using Microsoft.Extensions.Logging;

namespace Node.IniFileConverter;

/// <summary>
/// Converts encrypted .rwi settings files to readable .ini text files and back, using the
/// same AES-GCM format as .rw workflow files (WorkflowFileCrypto with a shared key and
/// magic; only the extension differs). Inputs and outputs are file paths; conversion
/// writes a sibling file with the same base name in the same directory, atomically
/// replacing an existing destination. Output pins publish only after conversion, and
/// only when connected, using the full absolute path.
/// </summary>
/// <remarks>
/// Optional <c>RwiPath</c> and <c>IniPath</c> parameters are static absolute paths. The file is
/// read at <see cref="Initialize"/>, where its settings JSON is broadcast so the GUI can show it
/// before the workflow starts, and again once at <see cref="Run"/>, where it is additionally
/// published through <see cref="_jsonOutputPin"/>. Both parse to the same INI JSON shape emitted
/// by Node.ReadIniFile. The parameter path chain does not write a conversion file or publish a
/// path output. Whenever settings JSON is produced (from a parameter path or from a path
/// received on an input pin) it is also broadcast on
/// <see cref="CFGBroadcastSubscriptions.CFGIniFileSettings"/>, regardless of whether any
/// subscriber exists.
/// </remarks>
public sealed class IniFileConverterNode : BaseNode
{
    private const string RwiExtension = ".rwi";
    private const string IniExtension = ".ini";

    private readonly BasePin _rwiInputPin =
        new("input_path_rwi", DataType.STRING, PinDirection.Input, required: false);

    private readonly BasePin _iniInputPin =
        new("input_path_ini", DataType.STRING, PinDirection.Input, required: false);

    private readonly BasePin _iniOutputPin =
        new("output_path_ini", DataType.STRING, PinDirection.Output);

    private readonly BasePin _rwiOutputPin =
        new("output_path_rwi", DataType.STRING, PinDirection.Output);

    private readonly BasePin _jsonOutputPin =
        new("output_string_json", DataType.STRING, PinDirection.Output);

    private ILogger? _logger;

    private ITopicBus? _topicBus;

    private ITopicSubscription? _saveSettingsSubscription;

    public IniFileConverterNode()
    {
        Uuid = "2BDF5291-88D8-4665-8AA8-F8081EB49EF7";
        AddParam();
        AddPins();
    }

    public override string Name => "Ini File Converter";
    public override string DisplayName { get; set; } = "Ini File Converter";
    public override string Category => "C";

    public override void AddPins()
    {
        AddInputPin(_rwiInputPin);
        AddInputPin(_iniInputPin);
        AddOutputPin(_iniOutputPin);
        AddOutputPin(_rwiOutputPin);
        AddOutputPin(_jsonOutputPin);
    }

    protected override void AddParam()
    {
        base.AddParam();
        AddParameter(new NodeParameter(
            "RwiPath", typeof(string), string.Empty, isEditable: true,
            group: "General", zone: "IniConverterZone"));
        AddParameter(new NodeParameter(
            "IniPath", typeof(string), string.Empty, isEditable: true,
            group: "General", zone: "IniConverterZone"));
    }

    public override void Configure(IReadOnlyDictionary<string, object?> parameters)
    {
        if (parameters.TryGetValue("RwiPath", out var rwi))
            Param("RwiPath").Value = ParameterValues.GetString(rwi, string.Empty) ?? string.Empty;
        if (parameters.TryGetValue("IniPath", out var ini))
            Param("IniPath").Value = ParameterValues.GetString(ini, string.Empty) ?? string.Empty;
    }

    public override Task Initialize(INodeContext context, CancellationToken ct = default)
    {
        _logger = context.Logger;
        _topicBus = ResolveTopicBus(context);

        // Settings are read as soon as the workflow is prepared, so the GUI can show them
        // before the workflow is started. Only the broadcast fires here: the output pin
        // stays in Run, where downstream nodes are started.
        TryBroadcastFromParameterPath("RwiPath", isRwi: true);
        TryBroadcastFromParameterPath("IniPath", isRwi: false);

        // The CFG Settings page can save at any time while settings are shown, so the save
        // request is handled for the whole prepared lifetime, not only while running.
        _saveSettingsSubscription?.Dispose();
        _saveSettingsSubscription = _topicBus.Subscribe(
            CFGBroadcastSubscriptions.CFGIniFileSettingsSave,
            message => OnSaveSettings(message));

        return Task.CompletedTask;
    }

    public override Task Run(INodeContext context, CancellationToken ct = default)
    {
        Running = true;

        TryPublishFromParameterPath("RwiPath", isRwi: true);
        TryPublishFromParameterPath("IniPath", isRwi: false);

        _logger?.LogTrace("Ini File Converter is running.");
        return Task.CompletedTask;
    }

    public override Task Stop(INodeContext context, CancellationToken ct = default)
    {
        Running = false;
        return Task.CompletedTask;
    }

    public override Task Shutdown(INodeContext context, CancellationToken ct = default)
    {
        Running = false;
        _saveSettingsSubscription?.Dispose();
        _saveSettingsSubscription = null;
        _topicBus = null;
        _logger = null;
        return Task.CompletedTask;
    }

    public override void ReceiveSample(BasePin pin, Sample? value)
    {
        if (value is not StringSample { StringValue: { } inputPath } ||
            string.IsNullOrWhiteSpace(inputPath))
        {
            return;
        }

        try
        {
            if (ReferenceEquals(pin, _rwiInputPin))
                ConvertRwiToIni(inputPath.Trim());
            else if (ReferenceEquals(pin, _iniInputPin))
                ConvertIniToRwi(inputPath.Trim());
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed for input {InputPath}: {Message}",
                inputPath,
                ex.Message);
        }
    }

    private void ConvertRwiToIni(string rwiPath)
    {
        var fullRwiPath = Path.GetFullPath(rwiPath);
        EnsureFile(fullRwiPath, RwiExtension);
        var ini = WorkflowFileCrypto.Decrypt(File.ReadAllBytes(fullRwiPath));
        ValidateIni(ini, fullRwiPath);

        var iniPath = Path.GetFullPath(Path.ChangeExtension(fullRwiPath, IniExtension));
        WriteAtomicText(iniPath, ini);
        _logger?.LogInformation(
            "Ini File Converter decrypted {RwiPath} to {IniPath}.",
            fullRwiPath,
            iniPath);
        PublishPath(_iniOutputPin, iniPath, "decrypted INI path");
        PublishJsonFromIni(ini, $"decrypted RWI {fullRwiPath}");
    }

    private void ConvertIniToRwi(string iniPath)
    {
        var fullIniPath = Path.GetFullPath(iniPath);
        EnsureFile(fullIniPath, IniExtension);
        var ini = File.ReadAllText(fullIniPath, Encoding.UTF8);
        ValidateIni(ini, fullIniPath);

        var rwiPath = Path.GetFullPath(Path.ChangeExtension(fullIniPath, RwiExtension));
        var encrypted = WorkflowFileCrypto.Encrypt(ini);
        WriteAtomicBytes(rwiPath, encrypted);
        _logger?.LogInformation(
            "Ini File Converter encrypted {IniPath} to {RwiPath}.",
            fullIniPath,
            rwiPath);
        PublishPath(_rwiOutputPin, rwiPath, "encrypted RWI path");
        PublishJsonFromIni(ini, $"INI file {fullIniPath}");
    }

    /// <summary>
    /// Resolves a configured parameter path once at <see cref="Run"/>. The file is read and
    /// parsed to settings JSON only; no conversion file is written and no path pin fires.
    /// Failures are logged and leave the node running.
    /// </summary>
    private void TryPublishFromParameterPath(string paramName, bool isRwi) =>
        TryReadParameterPath(paramName, isRwi, PublishJsonFromIni);

    /// <summary>
    /// Same as <see cref="TryPublishFromParameterPath"/> but broadcasts the settings JSON only,
    /// for <see cref="Initialize"/> where downstream nodes are not started yet.
    /// </summary>
    private void TryBroadcastFromParameterPath(string paramName, bool isRwi) =>
        TryReadParameterPath(paramName, isRwi, BroadcastJsonFromIni);

    private void TryReadParameterPath(string paramName, bool isRwi, Action<string, string> publish)
    {
        var path = ParameterValues.GetString(Param(paramName).Value);
        if (string.IsNullOrWhiteSpace(path))
            return;

        try
        {
            var fullPath = Path.GetFullPath(path.Trim());
            var ini = ReadSettingsIni(fullPath, isRwi);
            publish(ini, $"parameter {(isRwi ? "RWI" : "INI")} file {fullPath}");
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed to publish settings JSON from parameter {Parameter}: {Message}",
                paramName,
                ex.Message);
        }
    }

    /// <summary>Reads a settings file (.rwi decrypted, .ini as text) after validating it.</summary>
    private static string ReadSettingsIni(string fullPath, bool isRwi)
    {
        if (!isRwi)
        {
            EnsureFile(fullPath, IniExtension);
            var ini = File.ReadAllText(fullPath, Encoding.UTF8);
            ValidateIni(ini, fullPath);
            return ini;
        }

        EnsureFile(fullPath, RwiExtension);
        var decrypted = WorkflowFileCrypto.Decrypt(File.ReadAllBytes(fullPath));
        ValidateIni(decrypted, fullPath);
        return decrypted;
    }

    private void PublishPath(BasePin outputPin, string path, string operation)
    {
        if (outputPin.TargetCount == 0)
        {
            _logger?.LogWarning(
                "Ini File Converter generated {Path}, but output pin {Pin} is not connected.",
                path,
                outputPin.Name);
            return;
        }

        var sample = StringSample.CreateSample();
        sample.SetValue(path, outputPin.Name);
        outputPin.SendSampleWithDispatchLog(sample, operation);
    }

    /// <summary>
    /// Parses INI plain text into the shared ReadIniFile JSON shape. Parse failures are logged,
    /// reported through the warnings and yield null; they do not stop the node.
    /// </summary>
    private string? TrySerializeIni(string iniText, string source)
    {
        if (!IniFileParser.TryParse(iniText, out var parsed, out var parseError))
        {
            _logger?.LogError(
                "Ini File Converter failed to parse INI from {Source}: {Error}.",
                source,
                parseError);
            return null;
        }

        foreach (var warning in parsed.Warnings)
        {
            _logger?.LogWarning(
                "Ini File Converter parsed {Source} with warning: {Warning}.",
                source,
                warning);
        }

        return JsonSerializer.Serialize(parsed.Values);
    }

    /// <summary>Broadcasts the settings JSON only; used where the output pin must not fire.</summary>
    private void BroadcastJsonFromIni(string iniText, string source)
    {
        if (TrySerializeIni(iniText, source) is { } json)
            _ = BroadcastSettingsAsync(json, source);
    }

    /// <summary>
    /// Parses INI plain text into the shared ReadIniFile JSON shape and publishes it through
    /// <see cref="_jsonOutputPin"/>. Parse failures are logged and do not stop the node.
    /// </summary>
    private void PublishJsonFromIni(string iniText, string source)
    {
        if (TrySerializeIni(iniText, source) is not { } json)
            return;

        // The settings JSON is always broadcast, regardless of whether any subscriber exists.
        _ = BroadcastSettingsAsync(json, source);

        if (_jsonOutputPin.TargetCount == 0)
        {
            _logger?.LogWarning(
                "Ini File Converter generated settings JSON for {Source}, but output pin {Pin} is not connected.",
                source,
                _jsonOutputPin.Name);
            return;
        }

        var sample = StringSample.CreateSample();
        sample.SetValue(json, _jsonOutputPin.Name);
        _jsonOutputPin.SendSampleWithDispatchLog(sample, $"settings JSON from {source}");
    }

    private async Task BroadcastSettingsAsync(string json, string source)
    {
        var topic = CFGSIniFileSettingsBroadcasts.CFGSIniFileSettings;
        try
        {
            var sample = StringSample.CreateSample();
            sample.SetValue(json, "json");

            await (_topicBus ?? TopicBus.Instance).PublishAsync(
                topic,
                BroadcastTopicMessage.FromSample(sample),
                ct: CancellationToken.None).ConfigureAwait(false);

            _logger?.LogInformation(
                "Ini File Converter broadcast settings JSON from {Source} on {Topic}; length={Length}.",
                source,
                topic,
                json.Length);
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed to broadcast settings JSON from {Source} on {Topic}: {Message}",
                source,
                topic,
                ex.Message);
        }
    }

    /// <summary>
    /// Handles the CFG Settings save broadcast. The settings JSON is rendered back to INI text
    /// in the original section order and written encrypted to the RWI path. The file is created
    /// when the path is known but the file does not exist; when no path is configured the
    /// request is logged and ignored.
    /// </summary>
    private Task OnSaveSettings(TopicMessage message)
    {
        if (!string.Equals(message.Topic, CFGBroadcastSubscriptions.CFGIniFileSettingsSave, StringComparison.Ordinal))
            return Task.CompletedTask;

        try
        {
            if (message.Payload is not BroadcastTopicMessage broadcast)
            {
                _logger?.LogWarning("Ini File Converter ignored the save request: no broadcast payload.");
                return Task.CompletedTask;
            }

            // The GUI sends one Sample (FromSample); a SamplesByKey dictionary is accepted too.
            if ((broadcast.SamplesByKey?.Values.FirstOrDefault() ?? broadcast.Sample) is not { } sample)
            {
                _logger?.LogWarning("Ini File Converter ignored the save request: no sample payload.");
                return Task.CompletedTask;
            }

            var json = sample.GetValue(sample.Type) as string;
            if (string.IsNullOrWhiteSpace(json))
            {
                _logger?.LogWarning("Ini File Converter ignored the save request: empty JSON.");
                return Task.CompletedTask;
            }

            var values = JsonSerializer.Deserialize<Dictionary<string, string[]>>(json);
            if (values is null)
            {
                _logger?.LogWarning("Ini File Converter ignored the save request: JSON parsed to null.");
                return Task.CompletedTask;
            }

            var rwiPath = ParameterValues.GetString(Param("RwiPath").Value);
            if (string.IsNullOrWhiteSpace(rwiPath))
            {
                _logger?.LogWarning(
                    "Ini File Converter received a save request but no RwiPath is configured; nothing was written.");
                return Task.CompletedTask;
            }

            var fullRwiPath = Path.GetFullPath(rwiPath.Trim());
            var ini = RenderIni(values);
            ValidateIni(ini, fullRwiPath);

            var existed = File.Exists(fullRwiPath);
            Directory.CreateDirectory(Path.GetDirectoryName(fullRwiPath)!);
            WriteAtomicBytes(fullRwiPath, WorkflowFileCrypto.Encrypt(ini));
            _logger?.LogInformation(
                "Ini File Converter {Action} {RwiPath} from the CFG settings save broadcast.",
                existed ? "updated" : "created",
                fullRwiPath);

            PublishPath(_rwiOutputPin, fullRwiPath, "saved RWI path");
            PublishJsonFromIni(ini, $"saved RWI {fullRwiPath}");
        }
        catch (Exception ex)
        {
            _logger?.LogError(
                ex,
                "Ini File Converter failed to save settings from the CFG broadcast: {Message}",
                ex.Message);
        }

        return Task.CompletedTask;
    }

    /// <summary>
    /// Renders the broadcast settings dictionary back to INI text. Grouping keeps the
    /// original section order; "SECTION.KEY" entries become key=value lines and keys without
    /// a dot are the bare content line of their own section.
    /// </summary>
    private static string RenderIni(Dictionary<string, string[]> values)
    {
        var builder = new StringBuilder();
        string? currentSection = null;

        foreach (var pair in values)
        {
            var separatorIndex = pair.Key.IndexOf('.');
            var section = separatorIndex > 0 ? pair.Key[..separatorIndex] : pair.Key;
            var key = separatorIndex > 0 ? pair.Key[(separatorIndex + 1)..] : null;

            if (!string.Equals(section, currentSection, StringComparison.OrdinalIgnoreCase))
            {
                if (builder.Length > 0)
                    builder.AppendLine();
                builder.Append('[').Append(section).Append(']').AppendLine();
                currentSection = section;
            }

            foreach (var value in pair.Value ?? [])
            {
                builder.Append(key is null ? value : $"{key}={value}").AppendLine();
            }
        }

        return builder.ToString();
    }

    private static ITopicBus ResolveTopicBus(INodeContext context) =>
        context.GetService<ITopicBus>() ?? TopicBus.Instance;

    private static void EnsureFile(string path, string expectedExtension)
    {
        if (!File.Exists(path))
            throw new FileNotFoundException("Settings file not found.", path);
        if (!Path.GetExtension(path).Equals(expectedExtension, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException(
                $"Expected a '{expectedExtension}' settings file, got '{path}'.");
    }

    /// <summary>
    /// Lightweight content check: deep INI syntax validation stays with Node.ReadIniFile at
    /// workflow runtime. Rejects empty payloads and payloads without a single section header
    /// or non-comment line, which would otherwise silently encrypt a wrong file.
    /// </summary>
    private static void ValidateIni(string ini, string path)
    {
        if (string.IsNullOrWhiteSpace(ini))
            throw new InvalidDataException($"The settings file is empty: '{path}'.");

        foreach (var rawLine in ini.Split('\n'))
        {
            var line = rawLine.Trim('\r', ' ', '\t');
            if (line.Length == 0 || line.StartsWith('#') || line.StartsWith(';'))
                continue;

            return;
        }

        throw new InvalidDataException(
            $"The settings file has no section header and no content line: '{path}'.");
    }

    private static void WriteAtomicText(string path, string text)
    {
        var temp = path + ".tmp";
        File.WriteAllText(temp, text, new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
        File.Move(temp, path, overwrite: true);
    }

    private static void WriteAtomicBytes(string path, byte[] payload)
    {
        var temp = path + ".tmp";
        File.WriteAllBytes(temp, payload);
        File.Move(temp, path, overwrite: true);
    }

    private NodeParameter Param(string name) => NodeParameters.First(p => p.Name == name);
}
